"""`GitStoreCheck`: the container's git store answers with no VS Code attached and no
prompt.

`verify-container` asks `git credential fill` inside the container for each account of
the profile. A person who is signed in through VS Code has the extension's credential
helper behind git, which answers from the Mac, and a terminal that can ask would take a
password typed at it. Either would make a container whose own store is empty look signed
in, so the check runs `git` with the extension's socket variable removed and prompting
off, and only the store is left to answer.

The container here has a stand-in `git` that answers `credential fill` the way each of
those would, and runs the check's own script through real `sh`:

- with `REMOTE_CONTAINERS_IPC` set it answers, as the extension's helper does, from what
  it asks the Mac and not from the store;
- when it is allowed to prompt (`GIT_TERMINAL_PROMPT` is not `0`) it answers with what a
  person typed;
- otherwise it answers from the store, which is a file in the home folder, or it
  exits 128. A store can also hold a line with no password in it, and then the
  answer carries `password=` and nothing after it, which signs nobody in.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from devcontainer_config.profile_checks import GitStoreCheck
from profile_push_support import FakeContainer
from workflow_steps import write_stub

ITEM = "git store work-user"
HOST = "github.com"
USERNAME = "work-user"
SOCKET_VARIABLE = "REMOTE_CONTAINERS_IPC"
SOCKET = str(Path(tempfile.gettempdir()) / "vscode-remote-containers-ipc.sock")
STORE_FILE = ".stand-in-git-store"
EMPTY_STORE_FILE = ".stand-in-git-store-with-no-password"
NOT_ANSWERED = "is not answered by the container's git store"

# The exit status of `git credential fill` that has nothing to answer with and may not
# ask.
NO_ANSWER = 128

_STAND_IN_GIT = f"""\
[ "$1" = credential ] && [ "$2" = fill ] || exit 64
cat > /dev/null
if [ -n "${{{SOCKET_VARIABLE}:-}}" ]; then
  echo "password=answered-by-the-extension-helper"
  exit 0
fi
if [ -f "$HOME/{EMPTY_STORE_FILE}" ]; then
  echo "password="
  exit 0
fi
if [ -f "$HOME/{STORE_FILE}" ]; then
  echo "password=answered-by-the-store"
  exit 0
fi
if [ "${{GIT_TERMINAL_PROMPT:-1}}" != 0 ]; then
  echo "password=typed-at-the-prompt"
  exit 0
fi
exit {NO_ANSWER}
"""


def _container(
    root: Path, *, vscode: bool, stored: bool, without_a_password: bool = False
) -> FakeContainer:
    """A container whose `git` is the stand-in, with the extension attached and the
    store filled as the case says: with a credential, or with a line that holds no
    password."""
    environment = {SOCKET_VARIABLE: SOCKET} if vscode else {}
    container = FakeContainer(root, environment=environment)
    write_stub(container.root / "bin", "git", _STAND_IN_GIT)
    if stored:
        container.write(STORE_FILE, "a credential is stored\n")
    if without_a_password:
        container.write(EMPTY_STORE_FILE, "a line with no password is stored\n")
    return container


def _check(container: FakeContainer) -> str | None:
    return GitStoreCheck(ITEM, HOST, USERNAME).run(container)


@pytest.mark.parametrize(
    "vscode", [False, True], ids=["no extension", "extension attached"]
)
def test_a_store_that_holds_the_credential_answers_the_check(
    tmp_path: Path, vscode: bool
) -> None:
    container = _container(tmp_path, vscode=vscode, stored=True)

    assert _check(container) is None


def test_an_empty_store_is_not_made_to_answer_by_the_attaching_extension(
    tmp_path: Path,
) -> None:
    container = _container(tmp_path, vscode=True, stored=False)

    assert _check(container) == NOT_ANSWERED


def test_an_empty_store_is_not_made_to_answer_by_a_password_typed_at_a_prompt(
    tmp_path: Path,
) -> None:
    container = _container(tmp_path, vscode=False, stored=False)

    assert _check(container) == NOT_ANSWERED


def test_the_check_asks_for_the_host_and_the_account_of_the_item(
    tmp_path: Path,
) -> None:
    container = _container(tmp_path, vscode=False, stored=True)

    _check(container)

    asked = [call.stdin for call in container.calls]
    assert asked == [f"protocol=https\nhost={HOST}\nusername={USERNAME}\n\n"]


def test_a_store_that_answers_with_an_empty_password_is_not_an_answer(
    tmp_path: Path,
) -> None:
    """`git credential fill` prints `password=` for a store line that holds none, and
    exits 0. The check reads the answer for a password with something after the sign, so
    that answer is no more a signed-in account than a failed one."""
    container = _container(
        tmp_path, vscode=False, stored=False, without_a_password=True
    )

    assert _check(container) == NOT_ANSWERED

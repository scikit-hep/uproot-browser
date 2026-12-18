"""The login modal with the real pelicanfs and a fake ``pelican`` program."""

import concurrent.futures
import os
import pathlib
import sys
from collections.abc import Callable, Iterator

import pytest
import skhep_testdata
import textual.pilot
import textual.widgets
from conftest import WAIT_TIMEOUT, wait_until

from uproot_browser.tui import auth
from uproot_browser.tui.auth import AuthScreen
from uproot_browser.tui.browser import Browser

pelicanfs = pytest.importorskip("pelicanfs")
token_content_iterator = pytest.importorskip("pelicanfs.token_content_iterator")

pytestmark = [
    pytest.mark.skipif(
        sys.platform.startswith("win"),
        reason="pelicanfs ignores the handler on Windows",
    ),
    pytest.mark.skipif(
        not hasattr(pelicanfs, "set_auth_handler"), reason="Needs pelicanfs 2"
    ),
]

URL = "https://example.org/scitokens-server/device?user_code=ABC-123"
TOKEN = "eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlc2lnbmF0dXJl"
EVENT = skhep_testdata.data_path("uproot-Event.root")
SPEC = "osdf:///namespace/file.root"

LOGIN = f"""\
echo "Please navigate to the following URL and approve the request:"
echo "{URL}"
printf "Enter a password for the token file: "
read password || exit 1  # no input after a cancel
echo "$password" > password.txt
echo "{TOKEN}"
"""

WAIT = f"""\
echo "Please navigate to the following URL and approve the request:"
echo "{URL}"
echo $$ > pid.txt
exec sleep 120
"""


@pytest.fixture
def executor() -> Iterator[concurrent.futures.ThreadPoolExecutor]:
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        yield pool


@pytest.fixture
def pelican(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str], None]:
    """Put a ``pelican`` program with this shell script first on the PATH."""

    def make(script: str) -> None:
        program = tmp_path / "bin" / "pelican"
        program.parent.mkdir()
        program.write_text(f"#!/bin/sh\ncd {tmp_path}\n{script}")
        program.chmod(0o755)
        monkeypatch.setenv("PATH", f"{program.parent}{os.pathsep}{os.environ['PATH']}")

    return make


def fetch_token() -> str | None:
    """The login step of pelicanfs. A full open needs a federation."""
    tokens = token_content_iterator.TokenContentIterator(
        location=None,
        name="bearer_token",
        operation=None,
        destination_url=SPEC,
        pelican_url=SPEC,
        oidc_timeout_seconds=2 * WAIT_TIMEOUT,  # a timeout must not pass for a cancel
    )
    token: str | None = tokens._get_token_from_pelican_binary()  # noqa: SLF001
    return token


def lines(pilot: textual.pilot.Pilot[None]) -> list[str]:
    return [
        str(static.render())
        for static in pilot.app.screen.query("#auth-log Static").results(
            textual.widgets.Static
        )
    ]


def running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_login(
    executor: concurrent.futures.ThreadPoolExecutor,
    pelican: Callable[[str], None],
    tmp_path: pathlib.Path,
) -> None:
    pelican(LOGIN)
    async with Browser(EVENT).run_test() as pilot:
        remove = auth.install(pilot.app)
        assert remove is not None
        future = executor.submit(fetch_token)
        await wait_until(
            pilot, lambda: getattr(pilot.app.focused, "id", "") == "auth-password"
        )
        assert isinstance(pilot.app.screen, AuthScreen)
        assert URL in lines(pilot)
        assert lines(pilot)[-1].startswith("Enter a password")
        assert pilot.app.screen.query_one("#auth-open").display

        await pilot.press(*"secret", "enter")
        await wait_until(pilot, future.done)
        assert future.result() == TOKEN
        assert tmp_path.joinpath("password.txt").read_text() == "secret\n"
        # pelicanfs calls finish, which closes the screen
        await wait_until(pilot, lambda: not isinstance(pilot.app.screen, AuthScreen))
        remove()
    assert pelicanfs.set_auth_handler(None) is None


async def test_cancel_password(
    executor: concurrent.futures.ThreadPoolExecutor,
    pelican: Callable[[str], None],
    tmp_path: pathlib.Path,
) -> None:
    pelican(LOGIN)
    async with Browser(EVENT).run_test() as pilot:
        remove = auth.install(pilot.app)
        assert remove is not None
        future = executor.submit(fetch_token)
        await wait_until(
            pilot, lambda: getattr(pilot.app.focused, "id", "") == "auth-password"
        )
        await pilot.press("escape")
        await wait_until(pilot, future.done)
        assert future.result() is None
        assert not tmp_path.joinpath("password.txt").exists()
        assert not isinstance(pilot.app.screen, AuthScreen)
        remove()


async def test_cancel_wait(
    executor: concurrent.futures.ThreadPoolExecutor,
    pelican: Callable[[str], None],
    tmp_path: pathlib.Path,
) -> None:
    pelican(WAIT)
    async with Browser(EVENT).run_test() as pilot:
        remove = auth.install(pilot.app)
        assert remove is not None
        future = executor.submit(fetch_token)
        await wait_until(pilot, lambda: isinstance(pilot.app.screen, AuthScreen))
        await wait_until(pilot, lambda: URL in lines(pilot))
        await wait_until(pilot, tmp_path.joinpath("pid.txt").exists)
        await pilot.click("#auth-cancel")
        # pelicanfs polls cancelled, then stops pelican
        await wait_until(pilot, future.done)
        assert future.result() is None
        pid = int(tmp_path.joinpath("pid.txt").read_text())
        await wait_until(pilot, lambda: not running(pid))
        assert not isinstance(pilot.app.screen, AuthScreen)

        # A second login opens the screen again
        tmp_path.joinpath("pid.txt").unlink()
        future = executor.submit(fetch_token)
        await wait_until(pilot, lambda: isinstance(pilot.app.screen, AuthScreen))
        await pilot.press("escape")
        await wait_until(pilot, future.done)
        remove()

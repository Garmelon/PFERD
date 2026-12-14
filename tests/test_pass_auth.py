import asyncio
import configparser
import subprocess
from typing import Any

import pytest

from PFERD.auth.authenticator import AuthError
from PFERD.auth.pass_ import PassAuthenticator, PassAuthSection
from PFERD.logging import log


def _make_authenticator(passname: str = "kit/ilias") -> PassAuthenticator:
    parser = configparser.ConfigParser(interpolation=None)
    parser["auth:pass"] = {"type": "pass", "passname": passname}
    return PassAuthenticator("auth:pass", PassAuthSection(parser["auth:pass"]))


def test_pass_suspends_progress_output(monkeypatch: pytest.MonkeyPatch) -> None:
    observed_states: list[tuple[bool, bool]] = []

    def fake_check_output(cmd: list[str], *, text: bool = False, **kwargs: Any) -> str:
        assert cmd == ["pass", "show", "kit/ilias"]
        assert text is True
        observed_states.append((log._progress_suspended, log._live.is_started))
        return "secret-pass\nuser: alice\n"

    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    auth = _make_authenticator()

    async def run() -> tuple[str, str]:
        with log.show_progress(), log.crawl_bar("[bold bright_cyan]", "Crawling", "'test'"):
            assert not log._progress_suspended
            assert log._live.is_started
            creds = await auth.credentials()
            assert not log._progress_suspended
            assert log._live.is_started
            return creds

    assert asyncio.run(run()) == ("alice", "secret-pass")
    assert observed_states == [(True, False)]


def test_pass_restores_progress_output_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_check_output(cmd: list[str], *, text: bool = False, **kwargs: Any) -> str:
        assert log._progress_suspended
        assert not log._live.is_started
        raise subprocess.CalledProcessError(returncode=1, cmd=cmd)

    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    auth = _make_authenticator()

    async def run() -> None:
        with log.show_progress(), log.crawl_bar("[bold bright_cyan]", "Crawling", "'test'"):
            with pytest.raises(AuthError):
                await auth.credentials()
            assert not log._progress_suspended
            assert log._live.is_started

    asyncio.run(run())

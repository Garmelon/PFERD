import asyncio
import configparser
from pathlib import Path, PurePath
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from PFERD.auth import Authenticator, AuthError
from PFERD.auth.simple import SimpleAuthenticator, SimpleAuthSection
from PFERD.config import Config
from PFERD.crawl.crawler import CrawlError
from PFERD.crawl.ilias.ilias_web_crawler import IliasWebCrawler, IliasWebCrawlerSection
from PFERD.crawl.ilias.kit_ilias_html import IliasElementType, IliasPageElement
from PFERD.utils import soupify

LOGIN_FORM = '<form name="login_form" action="submit.php?attempt={attempt}"></form>'
LOGGED_IN = '<div class="il-maincontrols-metabar"></div>'


class RetryAuthenticator(Authenticator):
    def __init__(self) -> None:
        super().__init__("test")
        self.invalidations = 0

    async def credentials(self) -> tuple[str, str]:
        return "user", "correct" if self.invalidations else "wrong"

    def invalidate_credentials(self) -> None:
        self.invalidations += 1


def crawler(
    tmp_path: Path, auth: Authenticator, base_url: str = "https://ilias.example", **options: str
) -> IliasWebCrawler:
    parser = configparser.ConfigParser()
    parser["DEFAULT"] = {"working_dir": str(tmp_path)}
    parser["crawl:test"] = {
        **options,
        "type": "ilias-web",
        "base_url": base_url,
        "login_type": "local",
        "client_id": "test",
        "target": "desktop",
        "output_dir": "output",
        "auth": "auth:test",
    }
    return IliasWebCrawler(
        "crawl:test", IliasWebCrawlerSection(parser["crawl:test"]), Config(parser), {"auth:test": auth}
    )


def response(html: str, url: str = "https://ilias.example/login.php") -> MagicMock:
    result = MagicMock()
    result.url = url
    result.read = AsyncMock(return_value=html.encode())
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=result)
    return context


def test_local_login_retries_with_fresh_form(tmp_path: Path) -> None:
    auth = RetryAuthenticator()
    instance = crawler(tmp_path, auth)
    session = MagicMock(spec=aiohttp.ClientSession)
    session.get.side_effect = [response(LOGIN_FORM.format(attempt=i)) for i in (1, 2)]
    session.post.side_effect = [response(LOGIN_FORM.format(attempt=1)), response(LOGGED_IN)]
    instance.session = session

    asyncio.run(instance._authenticate())

    assert auth.invalidations == 1
    assert session.get.call_count == 2
    assert [call.args[0] for call in session.post.call_args_list] == [
        "https://ilias.example/submit.php?attempt=1",
        "https://ilias.example/submit.php?attempt=2",
    ]
    # Inspect the actual submitted credentials, rather than just the number of attempts.
    assert [
        {field[0]["name"]: field[2] for field in call.kwargs["data"]._fields}
        for call in session.post.call_args_list
    ] == [
        {"login_form/input_3/input_4": "user", "login_form/input_3/input_5": "wrong"},
        {"login_form/input_3/input_4": "user", "login_form/input_3/input_5": "correct"},
    ]


def test_local_login_rejects_invalid_configured_credentials(tmp_path: Path) -> None:
    parser = configparser.ConfigParser()
    parser["auth:test"] = {"username": "user", "password": "wrong"}
    auth = SimpleAuthenticator("test", SimpleAuthSection(parser["auth:test"]))
    instance = crawler(tmp_path, auth)
    session = MagicMock(spec=aiohttp.ClientSession)
    session.get.return_value = response(LOGIN_FORM.format(attempt=1))
    session.post.return_value = response(LOGIN_FORM.format(attempt=1))
    instance.session = session

    with pytest.raises(AuthError, match="Configured credentials are invalid"):
        asyncio.run(instance._authenticate())

    assert session.get.call_count == 1
    assert session.post.call_count == 1


@pytest.mark.parametrize("html", ["<html></html>", '<form name="login_form"></form>'])
def test_local_login_rejects_invalid_form(tmp_path: Path, html: str) -> None:
    auth = RetryAuthenticator()
    instance = crawler(tmp_path, auth)
    session = MagicMock(spec=aiohttp.ClientSession)
    session.get.return_value = response(html)
    instance.session = session

    with pytest.raises(CrawlError, match="Could not find"):
        asyncio.run(instance._authenticate())

    assert auth.invalidations == 0
    session.post.assert_not_called()


@pytest.mark.parametrize("base_url", ["https://ilias.example/ilias", "https://ilias.example/ilias/"])
def test_local_login_respects_base_url_path(tmp_path: Path, base_url: str) -> None:
    auth = RetryAuthenticator()
    auth.invalidations = 1  # Return the correct password on the first attempt
    instance = crawler(tmp_path, auth, base_url=base_url)
    session = MagicMock(spec=aiohttp.ClientSession)
    login_page = "https://ilias.example/ilias/login.php?client_id=test&cmd=force_login"
    session.get.return_value = response(LOGIN_FORM.format(attempt=1), url=login_page)
    session.post.return_value = response(LOGGED_IN)
    instance.session = session

    asyncio.run(instance._authenticate())

    assert session.get.call_args.args[0] == "https://ilias.example/ilias/login.php"
    assert session.post.call_args.args[0] == "https://ilias.example/ilias/submit.php?attempt=1"


@pytest.mark.parametrize(
    "action",
    ["ilias.php?cmd=post", "/ilias/ilias.php?cmd=post", "https://ilias.example/ilias/ilias.php?cmd=post"],
)
def test_local_login_resolves_form_action_against_login_page(tmp_path: Path, action: str) -> None:
    auth = RetryAuthenticator()
    auth.invalidations = 1  # Return the correct password on the first attempt
    instance = crawler(tmp_path, auth, base_url="https://ilias.example/ilias")
    session = MagicMock(spec=aiohttp.ClientSession)
    login_page = "https://ilias.example/ilias/login.php?client_id=test&cmd=force_login"
    session.get.return_value = response(f'<form name="login_form" action="{action}"></form>', url=login_page)
    session.post.return_value = response(LOGGED_IN)
    instance.session = session

    asyncio.run(instance._authenticate())

    assert session.post.call_args.args[0] == "https://ilias.example/ilias/ilias.php?cmd=post"


@pytest.mark.parametrize("base_url", ["https://ilias.example", "https://ilias.example/"])
@pytest.mark.parametrize(
    "path,expected",
    [
        ("goto.php", "https://ilias.example/goto.php"),
        ("/goto.php", "https://ilias.example/goto.php"),
        ("ilias.php?baseClass=ilDashboardGUI", "https://ilias.example/ilias.php?baseClass=ilDashboardGUI"),
        ("goto.php/file/1/download", "https://ilias.example/goto.php/file/1/download"),
    ],
)
def test_ilias_url_without_base_path(tmp_path: Path, base_url: str, path: str, expected: str) -> None:
    assert crawler(tmp_path, RetryAuthenticator(), base_url=base_url)._ilias_url(path) == expected


@pytest.mark.parametrize("base_url", ["https://ilias.example/ilias", "https://ilias.example/ilias/"])
@pytest.mark.parametrize(
    "path,expected",
    [
        ("goto.php", "https://ilias.example/ilias/goto.php"),
        ("/goto.php", "https://ilias.example/ilias/goto.php"),
        (
            "ilias.php?baseClass=ilDashboardGUI",
            "https://ilias.example/ilias/ilias.php?baseClass=ilDashboardGUI",
        ),
        ("goto.php/file/1/download", "https://ilias.example/ilias/goto.php/file/1/download"),
    ],
)
def test_ilias_url_with_base_path(tmp_path: Path, base_url: str, path: str, expected: str) -> None:
    assert crawler(tmp_path, RetryAuthenticator(), base_url=base_url)._ilias_url(path) == expected


@pytest.mark.parametrize("base_url", ["https://ilias.example/ilias", "https://ilias.example/ilias/"])
def test_internalize_images_respects_base_url_path(tmp_path: Path, base_url: str) -> None:
    instance = crawler(tmp_path, RetryAuthenticator(), base_url=base_url)
    instance._get_authenticated = AsyncMock(return_value=b"png")
    html = (
        '<div><img src="data/img.png"><img src="/ilias/data/abs.png">'
        '<img src="https://ilias.example/ilias2/other.png"><img src="https://elsewhere.example/x.png"></div>'
    )

    tag = asyncio.run(instance.internalize_images(soupify(html.encode())))

    fetched = [call.args[0] for call in instance._get_authenticated.call_args_list]
    assert fetched == ["https://ilias.example/ilias/data/img.png", "https://ilias.example/ilias/data/abs.png"]
    assert [str(img["src"]).startswith("data:") for img in tag.find_all("img")] == [True, True, False, False]


def test_ignored_links_are_not_resolved(tmp_path: Path) -> None:
    instance = crawler(tmp_path, RetryAuthenticator(), links="ignore")
    instance.session = MagicMock(spec=aiohttp.ClientSession)
    element = IliasPageElement(IliasElementType.LINK, "https://ilias.example/goto.php/webr/1", "Link")

    assert asyncio.run(instance._handle_link(element, PurePath("Link"))) is None
    instance.session.get.assert_not_called()

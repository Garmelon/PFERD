"""Tests for markup and URLs where ILIAS 9 differs from ILIAS 10."""

import asyncio
import configparser
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from bs4 import BeautifulSoup

from PFERD.auth import Authenticator
from PFERD.config import Config
from PFERD.crawl.crawler import CrawlError
from PFERD.crawl.ilias.ilias_web_crawler import IliasWebCrawler, IliasWebCrawlerSection
from PFERD.crawl.ilias.kit_ilias_html import IliasElementType, IliasPage, IliasSoup
from PFERD.utils import soupify

DASHBOARD_URL = "https://ilias.example/ilias.php?baseClass=ilDashboardGUI&cmd=show"
EXPORT_URL = "https://ilias.example/ilias.php?baseClass=ilLinkResourceHandlerGUI&ref_id=1&cmd=exportHTML"
BOOKMARKS = """<!DOCTYPE NETSCAPE-Bookmark-file-1>\r
<!-- This is an automatically generated file. -->
<DL><DT><A HREF="https://example.org/">Example</A><DD>Description</DL>
"""
LOGIN_PAGE = '<!DOCTYPE html><html><body><form name="login_form"></form></body></html>'


def crawler(tmp_path: Path) -> IliasWebCrawler:
    parser = configparser.ConfigParser()
    parser["DEFAULT"] = {"working_dir": str(tmp_path)}
    parser["crawl:test"] = {
        "type": "ilias-web",
        "base_url": "https://ilias.example",
        "login_type": "local",
        "client_id": "test",
        "target": "desktop",
        "auth": "auth:test",
    }
    auth = MagicMock(spec=Authenticator)
    return IliasWebCrawler(
        "crawl:test", IliasWebCrawlerSection(parser["crawl:test"]), Config(parser), {"auth:test": auth}
    )


def response(html: str, url: str = EXPORT_URL) -> MagicMock:
    result = MagicMock()
    result.url = url
    result.read = AsyncMock(return_value=html.encode())
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=result)
    context.__aexit__ = AsyncMock(return_value=None)
    return context


@pytest.mark.parametrize("block_id", ["block_pditems_0", "block_dash_fav_0"], ids=["ilias-9", "ilias-10"])
def test_desktop_finds_only_favourites(block_id: str) -> None:
    html = f"""
    <div id="{block_id}">
      <div class="il-item il-std-item">
        <img class="icon crs" src="./templates/default/images/standard/icon_crs.svg" alt="Course">
        <h4 class="il-item-title"><a href="https://ilias.example/goto.php/crs/1">Favourite</a></h4>
      </div>
    </div>
    <div id="block_pdmem_0">
      <div class="il-item il-std-item">
        <img class="icon crs" src="./templates/default/images/standard/icon_crs.svg" alt="Course">
        <h4 class="il-item-title"><a href="https://ilias.example/goto.php/crs/2">Membership</a></h4>
      </div>
    </div>
    """
    page = IliasPage(IliasSoup(soupify(html.encode()), DASHBOARD_URL), None)

    children = page.get_child_elements()

    assert [(child.name, child.type) for child in children] == [("Favourite", IliasElementType.COURSE)]


def test_link_export_without_redirect_is_resolved(tmp_path: Path) -> None:
    instance = crawler(tmp_path)
    instance.authenticate = AsyncMock()
    instance.session = MagicMock(spec=aiohttp.ClientSession)
    instance.session.get.return_value = response(BOOKMARKS)

    resolved = asyncio.run(instance._resolve_link_target(EXPORT_URL))

    assert isinstance(resolved, BeautifulSoup)
    assert [link.get("href") for link in resolved.select("a")] == ["https://example.org/"]
    instance.authenticate.assert_not_called()


def test_link_export_retries_after_login_page(tmp_path: Path) -> None:
    instance = crawler(tmp_path)
    instance.authenticate = AsyncMock()
    instance.session = MagicMock(spec=aiohttp.ClientSession)
    instance.session.get.side_effect = [response(LOGIN_PAGE), response(BOOKMARKS)]

    resolved = asyncio.run(instance._resolve_link_target(EXPORT_URL))

    assert isinstance(resolved, BeautifulSoup)
    instance.authenticate.assert_awaited_once()


def test_link_export_still_fails_if_login_page_persists(tmp_path: Path) -> None:
    instance = crawler(tmp_path)
    instance.authenticate = AsyncMock()
    instance.session = MagicMock(spec=aiohttp.ClientSession)
    instance.session.get.return_value = response(LOGIN_PAGE)

    with pytest.raises(CrawlError):
        asyncio.run(instance._resolve_link_target(EXPORT_URL))


def test_link_export_with_cmd_node_is_resolved(tmp_path: Path) -> None:
    instance = crawler(tmp_path)
    instance.authenticate = AsyncMock()
    instance.session = MagicMock(spec=aiohttp.ClientSession)
    html = '<a href="https://example.org/">Example</a>'
    instance.session.get.return_value = response(html, url=f"{EXPORT_URL}&cmdNode=ab:cd")

    resolved = asyncio.run(instance._resolve_link_target(EXPORT_URL))

    assert isinstance(resolved, BeautifulSoup)
    instance.authenticate.assert_not_called()


def test_inactive_link_resolves_to_none(tmp_path: Path) -> None:
    instance = crawler(tmp_path)
    instance.authenticate = AsyncMock()
    instance.session = MagicMock(spec=aiohttp.ClientSession)
    info_url = "https://ilias.example/ilias.php?baseClass=ilLinkResourceHandlerGUI&ref_id=1&cmd=infoScreen"
    instance.session.get.return_value = response("<html></html>", url=info_url)

    assert asyncio.run(instance._resolve_link_target(EXPORT_URL)) == "none"
    instance.authenticate.assert_not_called()

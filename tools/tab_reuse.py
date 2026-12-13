"""连现成浏览器时一直用同一个标签页，免得每批开一个、关一个（抖音、小红书共用）。"""
from playwright.async_api import BrowserContext, Page

import config
from tools import utils


def _enabled() -> bool:
    return bool(config.ENABLE_CDP_MODE and config.CDP_CONNECT_EXISTING)


async def open_page(browser_context: BrowserContext) -> Page:
    """有空白标签页就复用，没有就照旧新开。"""
    if _enabled():
        for page in browser_context.pages:
            if page.url == "about:blank":
                return page
    return await browser_context.new_page()


async def park_page(page: Page) -> None:
    """跑完把标签页退回空白页留给下一批；退不回去也不影响已采到的数据。"""
    if not _enabled():
        return
    try:
        await page.goto("about:blank", timeout=10000)
    except Exception as exc:
        utils.logger.warning(f"[tab_reuse] 标签页没退回空白页: {exc}")

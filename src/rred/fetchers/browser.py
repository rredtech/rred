"""Patchright (Playwright fork) browser with persistent per-strategy profiles."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import zlib
from collections.abc import Callable
from pathlib import Path

from patchright.async_api import BrowserContext, Page, Playwright, async_playwright
from patchright.async_api import TimeoutError as PWTimeout

from ..config import FetchConfig
from ..parser import SEARCH_UNIT
from .base import FetchError
from .cookies import load_cookies

log = logging.getLogger(__name__)

WINDOW_SIZES = [(1920, 1080), (1536, 864), (1440, 900), (1366, 768), (1680, 1050)]
# Reddit virtualizes the feed (old posts leave the DOM), so collect only ids not seen before.
COLLECT_NEW_JS = """(known) => { const k = new Set(known);
  return Array.from(document.querySelectorAll('shreddit-post'))
    .filter(e => e.id && !k.has(e.id)).map(e => [e.id, e.outerHTML]); }"""
COLLECT_SEARCH_JS = """(known) => { const k = new Set(known);
  return Array.from(document.querySelectorAll(%s))
    .map(e => [(e.querySelector('[id^="search-post-title-t3_"]') || {}).id, e.outerHTML])
    .filter(([id]) => id && !k.has(id)); }""" % json.dumps(SEARCH_UNIT)
# Per page kind: selector that marks loaded posts, collector script, and whether to capture the sub header.
PAGE_KINDS = {
    "listing": ("shreddit-post", COLLECT_NEW_JS, True),
    "search": (SEARCH_UNIT, COLLECT_SEARCH_JS, False),
}
# Attribute-only copies of the subreddit header, page-data JSON and banner holder, for parse_subreddit().
HEADER_JS = """() => {
  const parts = [];
  const h = document.querySelector('shreddit-subreddit-header');
  if (h) parts.push(h.cloneNode(false).outerHTML);
  const d = [...document.querySelectorAll('reddit-page-data')]
    .find(e => (e.getAttribute('data') || '').includes('"subreddit"'));
  if (d) parts.push(d.cloneNode(false).outerHTML);
  const b = document.querySelector('[style*="--small-banner"]');
  if (b) { const div = document.createElement('div'); div.setAttribute('style', b.getAttribute('style')); parts.push(div.outerHTML); }
  return parts.join('');
}"""
NEAR_BOTTOM_JS ="() => window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 200"


def _ua_metadata(product: str, user_agent: str, override: str | None) -> dict:
    """UA + client hints that agree with each other and with the real engine version."""
    full = product.split("/", 1)[1]
    major = full.split(".")[0]
    ua = override or user_agent.replace(f"HeadlessChrome/{full}", f"Chrome/{major}.0.0.0")
    grease = {"brand": "Not_A Brand", "version": "24"}
    brands = [{"brand": "Google Chrome", "version": major}, {"brand": "Chromium", "version": major}, grease]
    full_list = [{"brand": b["brand"], "version": full} for b in brands[:2]] + [
        {"brand": grease["brand"], "version": "24.0.0.0"}]
    return {
        "userAgent": ua,
        "acceptLanguage": "en-US,en",
        "platform": "Linux x86_64",
        "userAgentMetadata": {
            "brands": brands, "fullVersionList": full_list, "fullVersion": full,
            "platform": "Linux", "platformVersion": "6.8.0", "architecture": "x86",
            "model": "", "mobile": False, "bitness": "64", "wow64": False,
        },
    }


class BrowserManager:
    """Lazily launches one persistent Chrome profile per strategy; profiles survive restarts."""

    def __init__(self, cfg: FetchConfig, profiles_dir: Path):
        self.cfg = cfg
        self.profiles_dir = profiles_dir
        self._pw: Playwright | None = None
        self._contexts: dict[str, BrowserContext] = {}
        self._ua_overrides: dict[str, str | None] = {}
        self._version: dict | None = None
        self._lock = asyncio.Lock()
        self._loads = 0
        self.user_agent: str | None = None

    async def _launch(self, name: str) -> BrowserContext:
        if not self._pw:
            self._pw = await async_playwright().start()
        w, h = WINDOW_SIZES[zlib.crc32(name.encode()) % len(WINDOW_SIZES)]
        profile = self.profiles_dir / name
        profile.mkdir(parents=True, exist_ok=True)
        # Each process owns its profile dirs, so a lock here is stale; a recreated container (new hostname)
        # would otherwise leave headed Chrome stuck on a "profile in use on another computer" dialog.
        for lock in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            (profile / lock).unlink(missing_ok=True)
        kwargs: dict = {
            "user_data_dir": str(profile),
            "headless": self.cfg.headless,
            "no_viewport": True,
            "args": [f"--window-size={w},{h}", "--disable-dev-shm-usage", "--lang=en-US"],
        }
        if self.cfg.proxy:
            kwargs["proxy"] = {"server": self.cfg.proxy}
        if self.cfg.channel:
            try:
                return await self._pw.chromium.launch_persistent_context(channel=self.cfg.channel, **kwargs)
            except Exception as e:  # noqa: BLE001
                log.warning("channel %r unavailable (%s), using bundled chromium", self.cfg.channel,
                            str(e).splitlines()[0])
        return await self._pw.chromium.launch_persistent_context(**kwargs)

    async def context(self, name: str, cookies: list[dict] | None = None,
                      user_agent: str | None = None) -> BrowserContext:
        async with self._lock:
            ctx = self._contexts.get(name)
            if ctx is None:
                ctx = await self._launch(name)
                self._contexts[name] = ctx
            if cookies:
                await ctx.add_cookies(cookies)
            if user_agent is not None:
                self._ua_overrides[name] = user_agent
            return ctx

    async def drop_context(self, name: str) -> None:
        async with self._lock:
            ctx = self._contexts.pop(name, None)
            if ctx:
                await ctx.close()

    async def _new_page(self, name: str, ctx: BrowserContext) -> Page:
        page = await ctx.new_page()
        cdp = await ctx.new_cdp_session(page)
        if self._version is None:
            self._version = await cdp.send("Browser.getVersion")
        meta = _ua_metadata(self._version["product"], self._version["userAgent"],
                            self._ua_overrides.get(name) or self.cfg.user_agent)
        await cdp.send("Emulation.setUserAgentOverride", meta)
        self.user_agent = meta["userAgent"]
        return page

    async def _human_scroll(self, page: Page) -> None:
        size = await page.evaluate("() => [window.innerWidth, window.innerHeight]")
        await page.mouse.move(random.randint(200, max(201, size[0] - 300)),
                              random.randint(150, max(151, size[1] - 150)), steps=random.randint(5, 15))
        for _ in range(random.randint(8, 16)):
            await page.mouse.wheel(0, random.randint(250, 650))
            await asyncio.sleep(random.uniform(0.08, 0.35))
            if await page.evaluate(NEAR_BOTTOM_JS):
                break
        await asyncio.sleep(random.uniform(0.6, 1.6))

    async def load(self, name: str, url: str, max_posts: int,
                   stop: Callable[[list[str]], bool] | None = None, kind: str = "listing",
                   **ctx_kwargs) -> tuple[str, str]:
        """Open a listing or search page and scroll until max_posts are loaded or the results end."""
        ready, collect, with_header = PAGE_KINDS[kind]
        ctx = await self.context(name, **ctx_kwargs)
        timeout = self.cfg.page_timeout_s * 1000
        page = await self._new_page(name, ctx)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            # The JS challenge page auto-submits and navigates; shreddit-app appears once the real page loads.
            try:
                await page.wait_for_selector("shreddit-app", timeout=timeout)
                await page.wait_for_selector(ready, timeout=4000)
            except PWTimeout:
                return await page.content(), page.url

            header = await page.evaluate(HEADER_JS) if with_header else ""
            posts: dict[str, str] = dict(await page.evaluate(collect, []))
            batch = list(posts)
            stalls = rounds = 0
            while (len(posts) < max_posts and stalls < 2 and rounds < max_posts
                   and not (stop and batch and stop(batch))):
                rounds += 1
                await self._human_scroll(page)
                # Only wait for the next batch once at the bottom; mid-page just keep scrolling.
                at_bottom = await page.evaluate(NEAR_BOTTOM_JS)
                for _ in range(16 if at_bottom else 1):
                    new = await page.evaluate(collect, list(posts))
                    if new:
                        posts.update(new)
                        batch = [i for i, _ in new]
                        stalls = 0
                        break
                    await asyncio.sleep(0.5)
                else:
                    stalls += at_bottom
                log.debug("scroll: %d posts, stalls=%d, bottom=%s", len(posts), stalls, at_bottom)
            return "<html><body>" + header + "\n".join(posts.values()) + "</body></html>", page.url
        except PWTimeout as e:
            raise FetchError(f"{name}: page timeout") from e
        finally:
            await page.close()
            self._loads += 1
            if self._loads >= self.cfg.recycle_after:
                await self.recycle()

    async def recycle(self) -> None:
        async with self._lock:
            for ctx in self._contexts.values():
                await ctx.close()
            self._contexts.clear()
            self._loads = 0
            log.info("browser recycled")

    async def close(self) -> None:
        for ctx in self._contexts.values():
            try:
                await ctx.close()
            except Exception:  # noqa: BLE001
                pass
        self._contexts.clear()
        if self._pw:
            await self._pw.stop()
        self._pw = None


class BrowserStrategy:
    def __init__(self, name: str, manager: BrowserManager, cookies_path: Path | None = None):
        self.name = name
        self.manager = manager
        self.cookies_path = cookies_path
        self._mtime: float | None = None

    def available(self) -> bool:
        return self.name != "cookies" or (self.cookies_path is not None and self.cookies_path.exists())

    async def _cookies(self) -> list[dict] | None:
        if not self.cookies_path:
            return None
        mtime = self.cookies_path.stat().st_mtime
        if mtime == self._mtime:
            return None
        log.info("loading cookies from %s", self.cookies_path)
        cookies = load_cookies(self.cookies_path)
        self._mtime = mtime  # only after a successful parse, so a broken file is retried
        return cookies

    async def fetch(self, url: str, max_posts: int, stop=None, kind: str = "listing") -> tuple[str, str]:
        return await self.manager.load(self.name, url, max_posts, stop, kind=kind, cookies=await self._cookies())

    async def close(self) -> None:
        pass

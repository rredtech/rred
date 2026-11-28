"""FlareSolverr / Byparr client (both speak the FlareSolverr v1 API)."""

from __future__ import annotations

import logging

import httpx

from ..config import FetchConfig
from ..parser import PageState, classify, parse_listing
from .base import Blocked, FetchError, check_page
from .browser import BrowserManager
from .cookies import normalize_cookie

log = logging.getLogger(__name__)


class SolverStrategy:
    name = "solver"

    def __init__(self, cfg: FetchConfig, manager: BrowserManager):
        self.cfg = cfg
        self.manager = manager
        self.endpoint = (cfg.solver_url or "").rstrip("/") + "/v1"

    def available(self) -> bool:
        return bool(self.cfg.solver_url)

    async def _solve(self, url: str) -> dict:
        payload = {"cmd": "request.get", "url": url, "maxTimeout": self.cfg.solver_timeout_s * 1000}
        try:
            async with httpx.AsyncClient(timeout=self.cfg.solver_timeout_s + 15) as client:
                data = (await client.post(self.endpoint, json=payload)).json()
        except (httpx.HTTPError, ValueError) as e:
            raise Blocked(f"solver unreachable: {e}") from e
        if data.get("status") != "ok":
            raise Blocked(f"solver: {data.get('message') or data.get('status')}")
        return data.get("solution") or {}

    async def fetch(self, url: str, max_posts: int, stop=None, kind: str = "listing") -> tuple[str, str]:
        sol = await self._solve(url)
        html, final = sol.get("response") or "", sol.get("url") or url
        check_page(html, final, self.name)

        # Hand the solved session to our browser so it can scroll for more posts.
        cookies = [c for c in (normalize_cookie(c) for c in sol.get("cookies") or []) if c]
        try:
            await self.manager.drop_context(self.name)
            b_html, b_final = await self.manager.load(
                self.name, url, max_posts, stop, kind=kind, cookies=cookies, user_agent=sol.get("userAgent"))
            if classify(b_html, b_final) == PageState.OK:
                return b_html, b_final
        except FetchError as e:
            log.info("solver session handoff failed (%s); paginating through solver", e)

        if kind == "search":
            return html, final

        # Fallback: follow pagination fragments through the solver itself.
        chunks = [html]
        posts, next_url = parse_listing(html)
        count = len(posts)
        while next_url and count < max_posts:
            sol = await self._solve(next_url)
            page_posts, next_url = parse_listing(sol.get("response") or "")
            if not page_posts:
                break
            chunks.append(sol["response"])
            count += len(page_posts)
        return "\n".join(chunks), final

    async def close(self) -> None:
        pass

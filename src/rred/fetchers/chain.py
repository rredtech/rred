from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from ..config import Settings
from ..models import listing_url, search_url
from ..parser import parse_listing, parse_search, parse_subreddit
from .base import Blocked, FetchError, Gated, Listing, RateLimiter, Strategy, check_page
from .browser import BrowserManager, BrowserStrategy
from .solver import SolverStrategy

log = logging.getLogger(__name__)


class FetchChain:
    """Tries strategies in configured order; blocked strategies cool down before being retried."""

    def __init__(self, settings: Settings, strategies: list[Strategy] | None = None,
                 profiles: str = "profiles"):
        self.cfg = settings.fetch
        self.manager: BrowserManager | None = None
        if strategies is None:
            # Chrome locks a profile dir per process, so CLI runs next to `serve` need their own.
            self.manager = BrowserManager(self.cfg, settings.data_dir / profiles)
            built = {
                "browser": BrowserStrategy("browser", self.manager),
                "solver": SolverStrategy(self.cfg, self.manager),
                "cookies": BrowserStrategy("cookies", self.manager, settings.cookies_path()),
            }
            strategies = [built[n] for n in self.cfg.strategies]
        self.strategies = strategies
        self.limiter = RateLimiter(self.cfg.min_delay_s)
        self._lock = asyncio.Lock()
        self._cooldown: dict[str, float] = {}
        self.status: dict[str, dict] = {}

    def _ordered(self) -> list[Strategy]:
        avail = [s for s in self.strategies if s.available()]
        now = time.time()
        warm = [s for s in avail if self._cooldown.get(s.name, 0) <= now]
        return warm or avail

    def _mark(self, name: str, ok: bool, msg: str = "") -> None:
        self.status[name] = {"ok": ok, "at": int(time.time()), "message": msg}

    async def listing(
        self,
        sub: str,
        key: str,
        max_posts: int | None = None,
        stop: Callable[[list[str]], bool] | None = None,
        only: str | None = None,
    ) -> Listing:
        """Fetch up to max_posts for sub/key. `stop(page_ids)` ends pagination early (e.g. all already cached)."""
        return await self._fetch(listing_url(sub, key), f"r/{sub} {key}", max_posts or self.cfg.max_posts,
                                 stop, only, "listing")

    async def search(self, query: str, subs: list[str], sort: str, t: str | None, max_posts: int) -> Listing:
        """Post search on reddit.com, across all of Reddit or limited to subs."""
        url, label = search_url(query, subs, sort, t), f"search {'+'.join(subs) or 'all'} {sort}"
        try:
            return await self._fetch(url, label, max_posts, None, None, "search", track=False)
        except Blocked:
            # Reddit refuses search from a session that never loaded a page; one listing view unlocks it.
            warm = subs[0] if subs else "popular"
            await self._fetch(listing_url(warm, "hot"), f"warm-up r/{warm}", 1, None, None, "listing", track=False)
            return await self._fetch(url, label, max_posts, None, None, "search", track=False)

    async def _fetch(self, url: str, label: str, max_posts: int, stop, only: str | None, kind: str,
                     track: bool = True) -> Listing:
        strategies = [s for s in self.strategies if s.name == only] if only else self._ordered()
        if not strategies:
            raise FetchError("no fetch strategy available")
        errors: list[str] = []
        gated = False
        async with self._lock:
            for s in strategies:
                t0 = time.monotonic()
                try:
                    res = await self._run(s, url, max_posts, stop, kind)
                except Gated as e:
                    gated = True
                    errors.append(str(e))
                    continue
                except FetchError as e:
                    errors.append(str(e))
                    if track:
                        self._mark(s.name, False, str(e))
                        if isinstance(e, Blocked):
                            self._cooldown[s.name] = time.time() + self.cfg.strategy_cooldown_min * 60
                    log.warning("%s via %s failed: %s", label, s.name, e)
                    continue
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{s.name}: {type(e).__name__}: {e}")
                    if track:
                        self._mark(s.name, False, str(e))
                    log.exception("%s via %s crashed", label, s.name)
                    continue
                if track:
                    self._cooldown.pop(s.name, None)
                    self._mark(s.name, True)
                res.elapsed = time.monotonic() - t0
                res.errors = errors
                log.info("%s: %d posts via %s (%.1fs)", label, len(res.posts), s.name, res.elapsed)
                return res
        if gated:
            raise Gated("; ".join(errors))
        raise Blocked("all strategies failed: " + "; ".join(errors))

    async def _run(self, s: Strategy, url: str, max_posts: int, stop, kind: str = "listing") -> Listing:
        await self.limiter.wait()
        html, final_url = await s.fetch(url, max_posts, stop, kind=kind)
        check_page(html, final_url, s.name)
        parsed = parse_search(html) if kind == "search" else parse_listing(html)[0]
        seen: set[str] = set()
        posts = []
        for p in parsed:
            if p.id not in seen:
                seen.add(p.id)
                posts.append(p)
        info = parse_subreddit(html) if kind == "listing" else None
        if kind == "listing" and info is None and posts:
            log.info("no subreddit header on %s via %s", url, s.name)
        return Listing(posts=posts[:max_posts], strategy=s.name, sub_info=info)

    @property
    def user_agent(self) -> str | None:
        return self.manager.user_agent if self.manager else None

    async def close(self) -> None:
        for s in self.strategies:
            await s.close()
        if self.manager:
            await self.manager.close()

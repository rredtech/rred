from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from ..config import Settings
from ..models import listing_url
from ..parser import parse_listing, parse_subreddit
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
        max_posts = max_posts or self.cfg.max_posts
        url = listing_url(sub, key)
        strategies = [s for s in self.strategies if s.name == only] if only else self._ordered()
        if not strategies:
            raise FetchError("no fetch strategy available")
        errors: list[str] = []
        gated = False
        async with self._lock:
            for s in strategies:
                t0 = time.monotonic()
                try:
                    res = await self._run(s, url, max_posts, stop)
                except Gated as e:
                    gated = True
                    errors.append(str(e))
                    continue
                except FetchError as e:
                    errors.append(str(e))
                    self._mark(s.name, False, str(e))
                    if isinstance(e, Blocked):
                        self._cooldown[s.name] = time.time() + self.cfg.strategy_cooldown_min * 60
                    log.warning("r/%s %s via %s failed: %s", sub, key, s.name, e)
                    continue
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{s.name}: {type(e).__name__}: {e}")
                    self._mark(s.name, False, str(e))
                    log.exception("r/%s %s via %s crashed", sub, key, s.name)
                    continue
                self._cooldown.pop(s.name, None)
                self._mark(s.name, True)
                res.elapsed = time.monotonic() - t0
                res.errors = errors
                log.info("r/%s %s: %d posts via %s (%.1fs)", sub, key, len(res.posts), s.name, res.elapsed)
                return res
        if gated:
            raise Gated("; ".join(errors))
        raise Blocked("all strategies failed: " + "; ".join(errors))

    async def _run(self, s: Strategy, url: str, max_posts: int, stop) -> Listing:
        await self.limiter.wait()
        html, final_url = await s.fetch(url, max_posts, stop)
        check_page(html, final_url, s.name)
        parsed, _ = parse_listing(html)
        seen: set[str] = set()
        posts = []
        for p in parsed:
            if p.id not in seen:
                seen.add(p.id)
                posts.append(p)
        info = parse_subreddit(html)
        if info is None and posts:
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

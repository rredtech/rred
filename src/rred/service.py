from __future__ import annotations

import asyncio
import logging
from collections import defaultdict, deque
from dataclasses import replace

from .config import Settings
from .fetchers import FetchChain, FetchError
from .media import MediaDownloader
from .models import SUB_RE, InvalidRequest, Post, SubInfo, sort_key
from .store import Store, now

log = logging.getLogger(__name__)


class NotTracked(Exception):
    pass


class RateLimited(Exception):
    pass


class SearchDisabled(Exception):
    pass


SEARCH_CACHE_SIZE = 256


def pick_variant(variants: dict[int, str], max_width: int) -> str | None:
    """Largest preview no wider than max_width (smallest if all are wider); None means use the original."""
    if not max_width or not variants:
        return None
    fitting = [w for w in variants if w <= max_width]
    return variants[max(fitting) if fitting else min(variants)]


def normalize_sorts(sorts: list[str]) -> list[str]:
    out = []
    for s in sorts:
        sort, _, t = s.partition(":")
        key = sort_key(sort, t or None)
        if key not in out:
            out.append(key)
    return out


def seed_config_subs(settings: Settings, store: Store) -> None:
    """Sync subs listed in config.yaml into the DB; subs dropped from config are removed."""
    sched = settings.schedule
    names = set()
    for s in settings.subs:
        name = s.name.lower().removeprefix("r/")
        if not SUB_RE.match(name):
            raise InvalidRequest(f"invalid subreddit in config: {s.name!r}")
        names.add(name)
        store.upsert_sub(
            name,
            normalize_sorts(s.sorts or sched.default_sorts),
            s.interval_min or sched.default_interval_min,
            scheduled=True,
            from_config=True,
        )
    for sub in store.list_subs():
        if sub["from_config"] and sub["name"] not in names:
            store.remove_sub(sub["name"])


class Service:
    def __init__(self, settings: Settings, store: Store | None = None, chain: FetchChain | None = None):
        self.cfg = settings
        self.store = store or Store(settings.db_path)
        self.chain = chain or FetchChain(settings)
        self.media = MediaDownloader(settings, self.store)
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.media_wakeup = asyncio.Event()
        self._search_cache: dict[tuple, tuple[int, list[Post]]] = {}
        self._search_times: deque[int] = deque()
        self._search_lock = asyncio.Lock()
        seed_config_subs(settings, self.store)
        self.media.backfill_dims()

    async def refresh(self, sub: str, key: str, download: str = "background") -> dict:
        async with self._locks[f"{sub}:{key}"]:
            return await self._refresh(sub, key, download)

    async def _refresh(self, sub: str, key: str, download: str) -> dict:
        known = self.store.known_ids(sub, key)
        # For "new", reaching already-cached posts means nothing newer exists, once the cache holds a full window.
        full = len(known) >= self.chain.cfg.max_posts
        stop = (lambda ids: all(i in known for i in ids)) if key == "new" and full else None
        try:
            res = await self.chain.listing(sub, key, stop=stop)
        except FetchError as e:
            self.store.record_fetch(sub, key, False, None, 0, str(e))
            raise
        for p in res.posts:
            for m in p.media:
                if m.kind == "image":
                    m.fetch_url = pick_variant(m.variants, self.cfg.media.max_width)
        new = self.store.save_listing(sub, key, res.posts)
        if res.sub_info:
            self.store.save_sub_info(sub, res.sub_info)
        self.store.record_fetch(sub, key, True, res.strategy, len(res.posts))
        if getattr(self.chain, "user_agent", None):
            self.media.ua = self.chain.user_agent
        if self.cfg.media.mode == "local":
            if download == "wait":
                await self.media.run_pending(limit=1000)
            elif download == "background":
                self.media_wakeup.set()
        return {"sub": sub, "sort": key, "posts": len(res.posts), "new": new,
                "strategy": res.strategy, "elapsed": round(res.elapsed, 1)}

    async def ensure(self, sub: str, key: str, meta: dict) -> None:
        """Make sure the cache can answer sub/key, fetching on demand when missing or stale."""
        od = self.cfg.on_demand
        async with self._locks[f"{sub}:{key}"]:
            info = self.store.get_sub(sub)
            state = self.store.feed_state(sub, key) or {}
            last_ok = state.get("last_ok")
            if info and info["scheduled"] and key in info["sorts"] and last_ok:
                return  # scheduler keeps it fresh
            if last_ok and now() - last_ok < od.ttl_min * 60:
                return
            if not od.enabled:
                if not info:
                    raise NotTracked(sub)
                return
            fails = state.get("fail_count") or 0
            if fails and now() - (state.get("last_attempt") or 0) < min(60 * 2 ** fails, 3600):
                if last_ok:
                    meta["stale"].append(sub)
                    return
                raise FetchError(state.get("last_error") or "recent fetch failed")
            if info is None and self.store.count_new_on_demand(now() - 3600) >= od.max_new_per_hour:
                raise RateLimited("too many new on-demand subreddits this hour")
            try:
                await self._refresh(sub, key, "background")
            except FetchError as e:
                if last_ok:
                    meta["stale"].append(sub)
                    meta["errors"][sub] = str(e)
                    return
                raise
            self.store.add_on_demand_sub(sub, key, self.cfg.schedule.default_interval_min)

    async def get_feed(self, subs: list[str], key: str, limit: int, nsfw: bool,
                       after: str | None = None) -> tuple[list[Post], dict]:
        """Returns posts and meta: stale subs, fetch errors, and `after` (next page cursor or None)."""
        meta: dict = {"stale": [], "errors": {}}
        for sub in subs:
            await self.ensure(sub, key, meta)
        self.store.touch_request(subs)
        posts, more = self.store.feed_page(subs, key, limit, nsfw, self.cfg.cache.dedupe_reposts, after)
        meta["after"] = posts[-1].id if more and posts else None
        return posts, meta

    async def get_about(self, sub: str) -> SubInfo | None:
        """Header info for one subreddit, fetching its hot listing on demand if never seen."""
        info = self.store.get_sub_info(sub)
        if info is None:
            if self.store.get_sub(sub):
                # Tracked but header never captured: refetch, at most once a minute.
                state = self.store.feed_state(sub, "hot") or {}
                if now() - (state.get("last_attempt") or 0) > 60:
                    await self.refresh(sub, "hot")
            else:
                await self.ensure(sub, "hot", {"stale": [], "errors": {}})
            info = self.store.get_sub_info(sub)
        if info:
            self.store.touch_request([sub])
        return info

    async def search(self, query: str, subs: list[str], sort: str, t: str | None, limit: int,
                     nsfw: bool) -> tuple[list[Post], dict]:
        """Live Reddit search with a short memory cache. Returns posts and meta: cached, stale, error."""
        cfg = self.cfg.search
        if not cfg.enabled:
            raise SearchDisabled()
        key = (query.lower(), tuple(subs), sort, t)
        meta: dict = {"cached": False, "stale": False}
        async with self._search_lock:
            hit = self._search_cache.get(key)
            if hit and now() - hit[0] < cfg.ttl_min * 60:
                meta["cached"] = True
                posts = hit[1]
            else:
                try:
                    posts = await self._live_search(key, query, subs, sort, t)
                except (FetchError, RateLimited) as e:
                    if not hit:
                        raise
                    meta.update(cached=True, stale=True, error=str(e))
                    posts = hit[1]
        posts = [p for p in posts if nsfw or not p.nsfw]
        return posts[:limit], meta

    async def _live_search(self, key: tuple, query: str, subs: list[str], sort: str, t: str | None) -> list[Post]:
        cfg = self.cfg.search
        while self._search_times and now() - self._search_times[0] >= 3600:
            self._search_times.popleft()
        if len(self._search_times) >= cfg.max_per_hour:
            raise RateLimited("too many live searches this hour")
        self._search_times.append(now())
        res = await self.chain.search(query, subs, sort, t, cfg.max_posts)
        # Search results lack body and full media; prefer the cached post with fresh counts when we have it.
        stored = self.store.posts_by_ids([p.id for p in res.posts])
        posts = [replace(stored[p.id], score=p.score, comments=p.comments) if p.id in stored else p
                 for p in res.posts]
        if len(self._search_cache) >= SEARCH_CACHE_SIZE:
            self._search_cache.pop(min(self._search_cache, key=lambda k: self._search_cache[k][0]))
        self._search_cache[key] = (now(), posts)
        return posts

    async def close(self) -> None:
        await self.chain.close()
        self.store.close()

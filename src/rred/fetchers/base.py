from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from ..models import Post, SubInfo
from ..parser import PageState, classify


class FetchError(Exception):
    pass


class Blocked(FetchError):
    """Reddit refused this strategy (login wall, network block, unsolved challenge)."""


class Gated(FetchError):
    """Age gate: NSFW or nonexistent sub, needs a logged-in session."""


@dataclass
class Listing:
    posts: list[Post]
    strategy: str
    pages: int = 1
    elapsed: float = 0.0
    errors: list[str] = field(default_factory=list)
    sub_info: SubInfo | None = None


class Strategy(Protocol):
    name: str

    def available(self) -> bool: ...
    async def fetch(self, url: str, max_posts: int, stop: Callable[[list[str]], bool] | None = None,
                    kind: str = "listing") -> tuple[str, str]: ...
    async def close(self) -> None: ...


def check_page(html: str, final_url: str, strategy: str) -> None:
    state = classify(html, final_url)
    if state in (PageState.OK, PageState.EMPTY):
        return
    if state == PageState.AGE_GATE:
        raise Gated(f"{strategy}: age gate (NSFW or nonexistent subreddit)")
    raise Blocked(f"{strategy}: {state}")


class RateLimiter:
    """Global minimum spacing between requests to reddit.com."""

    def __init__(self, min_delay: float):
        self.min_delay = min_delay
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            delta = time.monotonic() - self._last
            if delta < self.min_delay:
                await asyncio.sleep(self.min_delay - delta)
            self._last = time.monotonic()

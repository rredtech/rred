from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlencode

SORTS = ("hot", "new", "top", "rising", "controversial")
SEARCH_SORTS = ("relevance", "hot", "top", "new", "comments")
TIMES = ("hour", "day", "week", "month", "year", "all")
MAX_QUERY = 512
SUB_RE = re.compile(r"^[A-Za-z0-9_]{2,21}$")
BASE = "https://www.reddit.com"


class InvalidRequest(ValueError):
    pass


def sort_key(sort: str = "hot", t: str | None = None) -> str:
    sort = (sort or "hot").lower()
    if sort not in SORTS:
        raise InvalidRequest(f"invalid sort {sort!r}")
    if sort in ("top", "controversial"):
        t = (t or "day").lower()
        if t not in TIMES:
            raise InvalidRequest(f"invalid t {t!r}")
        return f"{sort}:{t}"
    return sort


def split_sort_key(key: str) -> tuple[str, str | None]:
    sort, _, t = key.partition(":")
    return sort, t or None


def listing_url(sub: str, key: str) -> str:
    sort, t = split_sort_key(key)
    url = f"{BASE}/r/{sub}/{sort}/"
    return f"{url}?t={t}" if t else url


def search_params(query: str, sort: str = "relevance", t: str | None = None) -> tuple[str, str, str | None]:
    query = " ".join((query or "").split())
    if not query or len(query) > MAX_QUERY:
        raise InvalidRequest(f"query must be 1-{MAX_QUERY} characters")
    sort = (sort or "relevance").lower()
    if sort not in SEARCH_SORTS:
        raise InvalidRequest(f"invalid sort {sort!r}")
    t = t.lower() if t else None
    if t and t not in TIMES:
        raise InvalidRequest(f"invalid t {t!r}")
    return query, sort, t


def search_url(query: str, subs: list[str], sort: str = "relevance", t: str | None = None) -> str:
    """Reddit post search. Several subs go through the subreddit: operator, since r/a+b/search finds nothing."""
    params: dict[str, str] = {"q": query, "type": "posts"}
    path = "/search/"
    if len(subs) == 1:
        path = f"/r/{subs[0]}/search/"
        params["restrict_sr"] = "1"
    elif subs:
        params["q"] = f"{query} ({' OR '.join(f'subreddit:{s}' for s in subs)})"
    if sort != "relevance":
        params["sort"] = sort
    if t:
        params["t"] = t
    return f"{BASE}{path}?{urlencode(params)}"


def parse_subs(spec: str) -> list[str]:
    subs = [s for s in spec.split("+") if s]
    if not subs or any(not SUB_RE.match(s) for s in subs):
        raise InvalidRequest(f"invalid subreddit {spec!r}")
    return [s.lower() for s in subs]


@dataclass
class Media:
    kind: str  # image | video | thumbnail
    url: str
    idx: int = 0
    sha256: str | None = None
    mime: str | None = None
    ext: str | None = None
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    # Reddit's signed preview copies by width (from srcset); fetch_url is the one chosen for download.
    variants: dict[int, str] = field(default_factory=dict)
    fetch_url: str | None = None


@dataclass
class SubInfo:
    """Subreddit header data scraped from the listing page."""

    name: str  # display casing, e.g. "HomeNetworking"
    title: str | None = None
    description: str | None = None
    subreddit_id: str | None = None
    icon_url: str | None = None
    banner_url: str | None = None  # stored as a link only, never downloaded
    weekly_active_users: int | None = None
    weekly_contributions: int | None = None
    nsfw: bool = False
    quarantined: bool = False
    icon_sha: str | None = None
    icon_ext: str | None = None
    icon_width: int | None = None
    icon_height: int | None = None
    updated: int | None = None


@dataclass
class Post:
    id: str
    sub: str
    title: str
    author: str | None
    permalink: str
    url: str | None
    domain: str | None
    post_type: str
    created_utc: int
    score: int = 0
    comments: int = 0
    flair: str | None = None
    nsfw: bool = False
    spoiler: bool = False
    selftext_html: str | None = None
    author_id: str | None = None
    subreddit_id: str | None = None
    upvote_ratio: float | None = None
    media: list[Media] = field(default_factory=list)

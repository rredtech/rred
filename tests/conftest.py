from __future__ import annotations

from pathlib import Path

import pytest

from rred.config import Settings
from rred.fetchers import Blocked, FetchChain, Gated
from rred.parser import parse_listing
from rred.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def listing_html() -> str:
    return (FIXTURES / "listing.html").read_text()


@pytest.fixture
def posts(listing_html):
    return parse_listing(listing_html)[0]


@pytest.fixture
def settings(tmp_path, monkeypatch) -> Settings:
    monkeypatch.setenv("RRED_CONFIG", str(tmp_path / "missing.yaml"))
    s = Settings(data_dir=tmp_path / "data")
    s.media_dir.mkdir(parents=True)
    s.fetch.min_delay_s = 0
    return s


@pytest.fixture
def store(settings) -> Store:
    st = Store(settings.db_path)
    yield st
    st.close()


@pytest.fixture
def search_html() -> str:
    return (FIXTURES / "search.html").read_text()


class FakeStrategy:
    """Serves the fixture listing (or search page) for any URL; can be told to block or age-gate."""

    def __init__(self, html: str, name: str = "browser", search_html: str = ""):
        self.name = name
        self.html = html
        self.search_html = search_html
        self.calls: list[str] = []
        self.mode = "ok"

    def available(self) -> bool:
        return True

    async def fetch(self, url, max_posts, stop=None, kind="listing"):
        self.calls.append(url)
        if self.mode == "blocked":
            raise Blocked(f"{self.name}: network_block")
        if self.mode == "gated":
            raise Gated(f"{self.name}: age gate")
        return (self.search_html if kind == "search" else self.html), url

    async def close(self):
        pass


@pytest.fixture
def fake_chain(settings, listing_html, search_html):
    strat = FakeStrategy(listing_html, search_html=search_html)
    chain = FetchChain(settings, strategies=[strat])
    chain.fake = strat
    return chain


def stub_media(svc):
    """Avoid network: mark every pending media URL as a tiny local file."""
    import hashlib

    async def run_pending(limit=200):
        n = 0
        jobs = svc.store.pending_media(svc.media.kinds, 10**12, limit) + svc.store.pending_icons(10**12)
        for url, _fetch_url in jobs:
            data = url.encode()
            sha = hashlib.sha256(data).hexdigest()
            p = svc.media.file_path(sha, ".jpg")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            svc.store.add_media(url, sha, str(p.relative_to(svc.media.root)), "image/jpeg", ".jpg", len(data))
            n += 1
        return n

    svc.media.run_pending = run_pending

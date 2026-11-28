import feedparser
import pytest
from fastapi.testclient import TestClient

from rred.api import create_app
from rred.service import Service
from rred.store import Store

from .conftest import stub_media


@pytest.fixture
def svc(settings, fake_chain):
    s = Service(settings, store=Store(settings.db_path), chain=fake_chain)
    stub_media(s)
    return s


@pytest.fixture
def client(svc):
    with TestClient(create_app(svc, background=False)) as c:
        yield c


def test_on_demand_fetch_then_cache(client, svc):
    r = client.get("/api/r/testsub.json")
    assert r.status_code == 200
    assert r.json()["count"] == 6
    assert len(svc.chain.fake.calls) == 1
    assert client.get("/api/r/testsub.rss").status_code == 200
    assert len(svc.chain.fake.calls) == 1, "second request must be served from cache"
    assert svc.store.get_sub("testsub")["scheduled"] is False


def test_rss_and_sort_path(client, svc):
    r = client.get("/api/r/testsub/top.rss?t=week&limit=2")
    assert r.headers["content-type"].startswith("application/rss+xml")
    assert len(feedparser.parse(r.content).entries) == 2
    assert svc.chain.fake.calls[-1] == "https://www.reddit.com/r/testsub/top/?t=week"


def test_media_served_after_download(client, svc):
    import asyncio

    client.get("/api/r/testsub.json")
    asyncio.run(svc.media.run_pending())
    item = client.get("/api/r/testsub.json").json()["items"][0]
    url = item["media"][0]["url"]
    assert "/media/" in url
    r = client.get(url.replace("http://testserver", ""))
    assert r.status_code == 200 and r.content == b"https://i.redd.it/aaa111.jpeg"
    assert client.get("/api/r/testsub.json?media=links").json()["items"][0]["media"][0]["url"].startswith("https://i.redd.it/")


def test_validation_errors(client):
    assert client.get("/api/r/bad-name!.json").status_code == 400
    assert client.get("/api/r/testsub.json?sort=wat").status_code == 400
    assert client.get("/api/r/testsub.txt").status_code == 404
    assert client.get("/media/notahash.jpg").status_code == 404


def test_blocked_without_cache_is_502_and_stale_cache_served(client, svc):
    svc.chain.fake.mode = "blocked"
    assert client.get("/api/r/fresh.json").status_code == 502
    svc.chain.fake.mode = "ok"
    svc.chain._cooldown.clear()
    client.get("/api/r/testsub.json")
    svc.store.conn.execute("UPDATE feeds SET last_ok = last_ok - 100000")
    svc.chain.fake.mode = "blocked"
    r = client.get("/api/r/testsub.json")
    assert r.status_code == 200 and r.json()["stale"] == ["testsub"]


def test_age_gate_is_404(client, svc):
    svc.chain.fake.mode = "gated"
    assert client.get("/api/r/nsfwsub.json").status_code == 404


def test_api_token(settings, fake_chain):
    settings.api_token = "s3cret"
    svc = Service(settings, store=Store(settings.db_path), chain=fake_chain)
    stub_media(svc)
    with TestClient(create_app(svc, background=False)) as c:
        assert c.get("/api/r/testsub.json").status_code == 401
        assert c.get("/api/r/testsub.json?key=s3cret").status_code == 200
        assert c.get("/subs", headers={"Authorization": "Bearer s3cret"}).status_code == 200
        assert c.get("/api/r/testsub.json?key=%C5%BC").status_code == 401
        assert c.get("/healthz").json() == {"ok": True}
        assert "strategies" in c.get("/healthz?key=s3cret").json()


def test_access_log_redacts_key():
    import logging

    from rred.api import RedactKey

    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                            ("1.2.3.4", "GET", "/r/a.rss?limit=5&key=s3cret&x=1", "1.1", 200), None)
    RedactKey().filter(rec)
    assert "s3cret" not in rec.getMessage() and "key=***&x=1" in rec.getMessage()


def test_failed_on_demand_counts_toward_rate_limit(client, svc):
    svc.cfg.on_demand.max_new_per_hour = 2
    svc.chain.fake.mode = "gated"
    assert client.get("/api/r/nope1.json").status_code == 404
    assert client.get("/api/r/nope2.json").status_code == 404
    assert client.get("/api/r/nope3.json").status_code == 429
    assert len(svc.chain.fake.calls) == 2


def test_on_demand_disabled(settings, fake_chain):
    settings.on_demand.enabled = False
    svc = Service(settings, store=Store(settings.db_path), chain=fake_chain)
    with TestClient(create_app(svc, background=False)) as c:
        assert c.get("/api/r/testsub.json").status_code == 404


def test_config_subs_seeded_and_scheduler_not_blocking(settings, fake_chain):
    from rred.config import SubConfig

    settings.subs = [SubConfig(name="testsub", sorts=["hot", "top:week"])]
    svc = Service(settings, store=Store(settings.db_path), chain=fake_chain)
    stub_media(svc)
    sub = svc.store.get_sub("testsub")
    assert sub["scheduled"] and sub["from_config"] and sub["sorts"] == ["hot", "top:week"]
    with TestClient(create_app(svc, background=False)) as c:
        assert c.get("/api/r/testsub.json").status_code == 200  # no cache yet -> one fetch
        svc.store.conn.execute("UPDATE feeds SET last_ok = last_ok - 100000")
        c.get("/api/r/testsub.json")
        assert len(fake_chain.fake.calls) == 1, "scheduled feeds are refreshed by the scheduler, not requests"

from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from rred.api import create_app
from rred.models import InvalidRequest, search_params, search_url
from rred.parser import PageState, classify, parse_search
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


def qs(url):
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


def test_parse_search_units(search_html):
    posts = parse_search(search_html)
    assert [p.id for p in posts] == ["t3_img001", "t3_new777"]
    a, b = posts
    assert (a.title, a.sub, a.author, a.author_id, a.subreddit_id) == ("A photo & more", "testsub", "alice", "t2_alice", "t5_test")
    assert a.permalink == "https://www.reddit.com/r/testsub/comments/img001/a_photo/"
    assert (a.score, a.comments, a.created_utc) == (2859, 591, 1795227710)
    assert [(m.kind, m.url) for m in a.media] == [("thumbnail", "https://preview.redd.it/thumb001.jpeg?width=140&height=102&s=abc")]
    assert a.selftext_html is None and a.post_type == "search"
    assert (b.nsfw, b.spoiler, b.score, b.comments) == (True, True, 149, 49)
    assert b.selftext_html == "<p>file-based secrets work on standalone Compose &lt;3</p>"
    assert b.created_utc == 1795361514 and b.media == []


def test_classify_search_page(search_html):
    assert classify(search_html) == PageState.OK
    assert classify("<html><shreddit-app></shreddit-app></html>") == PageState.EMPTY


def test_search_url_forms():
    one = search_url("docker compose", ["homelab"], "new", "week")
    assert one.startswith("https://www.reddit.com/r/homelab/search/?")
    assert qs(one) == {"q": "docker compose", "type": "posts", "restrict_sr": "1", "sort": "new", "t": "week"}
    many = search_url("docker", ["homelab", "selfhosted"])
    assert urlparse(many).path == "/search/"
    assert qs(many)["q"] == "docker (subreddit:homelab OR subreddit:selfhosted)"
    assert "sort" not in qs(many)
    assert urlparse(search_url("x", [])).path == "/search/"


def test_search_params_validation():
    assert search_params("  a   b ", "TOP", "Week") == ("a b", "top", "week")
    for bad in [("", "relevance", None), ("x" * 513, "relevance", None), ("x", "rising", None), ("x", "new", "decade")]:
        with pytest.raises(InvalidRequest):
            search_params(*bad)


def test_api_search_then_memory_cache(client, svc):
    r = client.get("/api/search.json?q=photo&sub=testsub&sort=top&t=week")
    assert r.status_code == 200
    body = r.json()
    assert (body["query"], body["subreddit"], body["sort"], body["t"]) == ("photo", "testsub", "top", "week")
    assert body["cached"] is False and body["count"] == 2
    assert body["items"][0]["media"][0]["url"].startswith("https://preview.redd.it/")
    assert svc.chain.fake.calls[-1].startswith("https://www.reddit.com/r/testsub/search/?")
    again = client.get("/api/search.json?q=PHOTO&sub=testsub&sort=top&t=week").json()
    assert again["cached"] is True
    assert len(svc.chain.fake.calls) == 1


def test_api_search_prefers_cached_post_with_fresh_counts(client, svc):
    client.get("/api/r/testsub.json")
    item = client.get("/api/search.json?q=photo").json()["items"][0]
    assert item["id"] == "t3_img001"
    assert item["type"] == "image" and item["title"] == "A photo"
    assert (item["score"], item["comments"]) == (2859, 591)


def test_api_search_nsfw_filter(client):
    assert client.get("/api/search.json?q=x&nsfw=0").json()["count"] == 1
    assert client.get("/api/search.json?q=x&nsfw=1").json()["count"] == 2


def test_api_search_errors(client, svc):
    assert client.get("/api/search.json").status_code == 400
    assert client.get("/api/search.json?q=x&sort=rising").status_code == 400
    assert client.get("/api/search.json?q=x&sub=bad-name!").status_code == 400
    svc.chain.fake.mode = "blocked"
    assert client.get("/api/search.json?q=blocked").status_code == 502
    assert svc.chain.status == {}, "search failures must not mark strategies unhealthy"
    assert svc.chain._cooldown == {}


def test_blocked_search_warms_session_and_retries(client, svc):
    fake = svc.chain.fake
    real_fetch = fake.fetch
    warmed = []

    async def fetch(url, max_posts, stop=None, kind="listing"):
        if kind == "listing":
            warmed.append(url)
        elif not warmed:
            fake.calls.append(url)
            from rred.fetchers import Blocked
            raise Blocked("browser: network_block")
        return await real_fetch(url, max_posts, stop, kind)

    fake.fetch = fetch
    r = client.get("/api/search.json?q=photo&sub=testsub+othersub")
    assert r.status_code == 200 and r.json()["count"] == 2
    assert warmed == ["https://www.reddit.com/r/testsub/hot/"]
    searches = [u.split("?")[0] for u in fake.calls if "/search/" in u]
    assert searches == ["https://www.reddit.com/search/"] * 2


def test_api_search_stale_on_failure(client, svc):
    assert client.get("/api/search.json?q=photo").status_code == 200
    svc.cfg.search.ttl_min = 0
    svc.chain.fake.mode = "blocked"
    body = client.get("/api/search.json?q=photo").json()
    assert body["stale"] is True and body["count"] == 2 and "network_block" in body["error"]


def test_api_search_hourly_cap(client, svc):
    svc.cfg.search.max_per_hour = 2
    assert client.get("/api/search.json?q=a").status_code == 200
    assert client.get("/api/search.json?q=b").status_code == 200
    assert client.get("/api/search.json?q=c").status_code == 429
    assert client.get("/api/search.json?q=a").status_code == 200, "cached searches stay available"


def test_api_search_disabled(client, svc):
    svc.cfg.search.enabled = False
    assert client.get("/api/search.json?q=x").status_code == 404


def test_api_search_token(settings, fake_chain):
    settings.api_token = "s3cret"
    svc = Service(settings, store=Store(settings.db_path), chain=fake_chain)
    with TestClient(create_app(svc, background=False)) as c:
        assert c.get("/api/search.json?q=x").status_code == 401
        assert c.get("/api/search.json?q=x", headers={"Authorization": "Bearer s3cret"}).status_code == 200

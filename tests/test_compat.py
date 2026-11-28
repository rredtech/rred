import json
import struct

import feedparser
import pytest
from fastapi.testclient import TestClient

from rred import compat
from rred.api import create_app
from rred.media import image_size
from rred.service import Service
from rred.store import Store

from .conftest import stub_media


@pytest.fixture
def client(settings, fake_chain):
    svc = Service(settings, store=Store(settings.db_path), chain=fake_chain)
    stub_media(svc)
    with TestClient(create_app(svc, background=False)) as c:
        c.svc = svc
        yield c


def children(r):
    return {c["data"]["name"]: c["data"] for c in r.json()["data"]["children"]}


@pytest.mark.parametrize("path", ["/r/testsub/.json", "/r/testsub.json", "/r/testsub/hot/.json", "/r/testsub/hot.json"])
def test_reddit_json_paths(client, path):
    r = client.get(path)
    assert r.status_code == 200
    body = r.json()
    assert body["kind"] == "Listing"
    assert {c["kind"] for c in body["data"]["children"]} == {"t3"}
    assert body["data"]["dist"] == 6


@pytest.mark.parametrize("path", ["/r/testsub/.rss", "/r/testsub.rss", "/r/testsub/new/.rss", "/r/testsub/top/.rss?t=week"])
def test_reddit_rss_paths(client, path):
    r = client.get(path)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/atom+xml")
    f = feedparser.parse(r.content)
    assert not f.bozo, f.bozo_exception
    assert f.version == "atom10" and len(f.entries) == 6


def test_t3_fields(client):
    d = children(client.get("/r/testsub/.json?raw_json=1"))
    img = d["t3_img001"]
    assert img["id"] == "img001" and img["subreddit"] == "testsub" and img["subreddit_name_prefixed"] == "r/testsub"
    assert img["permalink"] == "/r/testsub/comments/img001/a_photo/"
    assert img["num_comments"] == 12 and img["score"] == img["ups"] == 345
    assert img["upvote_ratio"] == 0.97 and img["author_fullname"] == "t2_alice" and img["subreddit_id"] == "t5_test"
    assert img["link_flair_text"] == "OC" and img["post_hint"] == "image" and img["is_self"] is False
    assert isinstance(img["created_utc"], float)
    assert img["preview"]["images"][0]["source"]["url"].startswith("http")

    gal = d["t3_gal002"]
    assert gal["is_gallery"] is True
    ids = [i["media_id"] for i in gal["gallery_data"]["items"]]
    assert ids == ["g1", "g2", "g3"]
    assert gal["media_metadata"]["g1"]["s"]["u"]

    vid = d["t3_vid003"]
    rv = vid["secure_media"]["reddit_video"]
    assert vid["is_video"] is True and vid["over_18"] is True and vid["post_hint"] == "hosted:video"
    assert (rv["width"], rv["height"], rv["duration"]) == (608, 1080, 5)
    assert rv["fallback_url"] == "https://packaged-media.redd.it/vvv333/1080.mp4"

    txt = d["t3_txt004"]
    assert txt["is_self"] is True and txt["thumbnail"] == "self" and "post_hint" not in txt
    assert txt["selftext"] == "Hello world"
    assert txt["selftext_html"] == '<!-- SC_OFF --><div class="md"><p>Hello <b>world</b></p></div><!-- SC_ON -->'

    assert d["t3_lnk005"]["post_hint"] == "link" and d["t3_lnk005"]["url"] == "https://example.com/article"
    assert d["t3_xp006"]["crosspost_parent"] == "t3_orig"


def test_legacy_escaping_without_raw_json(client):
    escaped = children(client.get("/r/testsub/.json"))["t3_txt004"]
    raw = children(client.get("/r/testsub/.json?raw_json=1"))["t3_txt004"]
    assert escaped["title"] == "Text &amp; stuff" and raw["title"] == "Text & stuff"
    assert escaped["selftext_html"].startswith("&lt;!-- SC_OFF --&gt;")


def test_pagination_with_after(client):
    first = client.get("/r/testsub/.json?limit=4&raw_json=1").json()["data"]
    assert first["dist"] == 4 and first["after"] == "t3_txt004"
    second = client.get(f"/r/testsub/.json?limit=4&after={first['after']}").json()["data"]
    assert [c["data"]["name"] for c in second["children"]] == ["t3_lnk005", "t3_xp006"]
    assert second["after"] is None
    # Bare ids (without the t3_ prefix) are accepted too.
    assert client.get("/r/testsub/.json?limit=4&after=txt004").json()["data"]["dist"] == 2


def test_atom_matches_reddit_layout(client):
    f = feedparser.parse(client.get("/r/testsub/new/.rss").content)
    assert f.feed.title == "newest submissions : TestSub"
    e = next(x for x in f.entries if x.id == "t3_img001")
    assert e.author == "/u/alice"
    assert e.link == "https://www.reddit.com/r/testsub/comments/img001/a_photo/"
    assert e.tags[0]["term"] == "testsub" and e.tags[0]["label"] == "r/testsub"
    assert "submitted by" in e.content[0].value and "[comments]" in e.content[0].value
    assert e.media_thumbnail[0]["url"]
    text = next(x for x in f.entries if x.id == "t3_txt004")
    assert '<div class="md">' in text.content[0].value


def test_reddit_errors_are_json(client):
    client.svc.chain.fake.mode = "gated"
    r = client.get("/r/nsfwsub/.json")
    assert r.status_code == 404 and r.json()["error"] == 404
    assert client.get("/r/bad!name/.json").json()["error"] == 400


def test_native_api_still_available(client):
    body = client.get("/api/r/testsub.json").json()
    assert body["count"] == 6 and "items" in body


def test_cli_compat_listing_json_roundtrip(store, posts):
    store.save_listing("testsub", "hot", posts)
    out = compat.listing(store.feed(["testsub"], "hot", 10), False, "links", "http://h", raw_json=True)
    assert json.loads(json.dumps(out))["data"]["children"][0]["data"]["url"] == "https://i.redd.it/aaa111.jpeg"


def test_image_size_sniffing(tmp_path):
    png = tmp_path / "a.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 640, 480) + b"\x08\x02\x00\x00\x00")
    gif = tmp_path / "a.gif"
    gif.write_bytes(b"GIF89a" + struct.pack("<HH", 320, 200) + b"\x00" * 10)
    webp = tmp_path / "a.webp"
    webp.write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8X" + b"\x0a\x00\x00\x00" + b"\x00" * 4
                     + (1919).to_bytes(3, "little") + (1079).to_bytes(3, "little"))
    assert image_size(png) == (640, 480)
    assert image_size(gif) == (320, 200)
    assert image_size(webp) == (1920, 1080)
    assert image_size(tmp_path / "missing.jpg") is None


def test_scheduler_backoff_never_shorter_than_interval(settings, fake_chain):
    from rred.scheduler import is_due
    from rred.store import now

    settings.schedule.max_backoff_min = 60
    svc = Service(settings, store=Store(settings.db_path), chain=fake_chain)
    sub = {"name": "slow", "interval_min": 240}
    svc.store.record_fetch("slow", "hot", False, None, 0, "x")
    svc.store.conn.execute("UPDATE feeds SET last_attempt=?", (now() - 120 * 60,))
    assert not is_due(svc, sub, "hot")

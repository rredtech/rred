import asyncio
import struct

import httpx
import pytest
from fastapi.testclient import TestClient

from rred.api import create_app
from rred.service import Service, pick_variant
from rred.store import Store

from .conftest import stub_media

ORIG = "https://i.redd.it/aaa111.jpeg"
P = "https://preview.redd.it/a-photo-v0-aaa111.jpeg?width={w}&s=p{w}"
# Minimal WebP (VP8X) header so image_size() can read 640x480.
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8X" + b"\x0a\x00\x00\x00" + b"\x00" * 4 \
    + (639).to_bytes(3, "little") + (479).to_bytes(3, "little")
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", 4000, 3000) + b"\x08\x02\x00\x00\x00"


def test_parser_reads_preview_variants(posts):
    img = posts[0].media[0]
    assert img.url == ORIG
    assert img.variants == {w: P.format(w=w) for w in (320, 640, 1080)}
    gallery = next(p for p in posts if p.id == "t3_gal002")
    assert sorted(gallery.media[2].variants) == [320, 1080]


@pytest.mark.parametrize("max_width,expected", [(1080, 1080), (700, 640), (640, 640), (100, 320), (0, None)])
def test_pick_variant(max_width, expected):
    variants = {w: f"u{w}" for w in (320, 640, 1080)}
    assert pick_variant(variants, max_width) == (f"u{expected}" if expected else None)
    assert pick_variant({}, 1080) is None


def _service(settings, fake_chain, requests):
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if "preview.redd.it" in str(request.url):
            return httpx.Response(200, content=WEBP, headers={"content-type": "image/webp"})
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})

    svc = Service(settings, store=Store(settings.db_path), chain=fake_chain)
    svc.media.transport = httpx.MockTransport(handler)
    return svc


def test_downloads_preview_copy_as_webp(settings, fake_chain):
    settings.media.max_width = 640
    requests: list[httpx.Request] = []
    svc = _service(settings, fake_chain, requests)
    asyncio.run(svc.refresh("testsub", "hot", download="wait"))
    img_req = next(r for r in requests if "aaa111" in str(r.url))
    assert str(img_req.url) == P.format(w=640)
    assert "image/webp" in img_req.headers["accept"]
    # Cached under the original URL, so links mode and dedupe still use i.redd.it.
    media = svc.store.feed(["testsub"], "hot", 10)[0].media[0]
    assert media.url == ORIG and media.mime == "image/webp" and media.ext == ".webp"
    assert (media.width, media.height) == (640, 480)
    assert not any(str(r.url) == ORIG for r in requests)


def test_max_width_zero_downloads_originals(settings, fake_chain):
    settings.media.max_width = 0
    settings.media.prefer_webp = False
    requests: list[httpx.Request] = []
    svc = _service(settings, fake_chain, requests)
    asyncio.run(svc.refresh("testsub", "hot", download="wait"))
    img_req = next(r for r in requests if "aaa111" in str(r.url))
    assert str(img_req.url) == ORIG and "webp" not in img_req.headers["accept"]
    media = svc.store.feed(["testsub"], "hot", 10)[0].media[0]
    assert (media.width, media.height) == (4000, 3000)


def test_gzip_on_feeds_not_on_media(settings, fake_chain):
    svc = Service(settings, store=Store(settings.db_path), chain=fake_chain)
    stub_media(svc)
    with TestClient(create_app(svc, background=False)) as c:
        for path in ("/r/testsub/.json", "/r/testsub/.rss", "/api/r/testsub.json", "/api/r/testsub.rss"):
            r = c.get(path, headers={"Accept-Encoding": "gzip"})
            assert r.status_code == 200 and r.headers.get("content-encoding") == "gzip", path
        asyncio.run(svc.media.run_pending())
        url = c.get("/api/r/testsub.json").json()["items"][0]["media"][0]["url"]
        r = c.get(url.replace("http://testserver", ""), headers={"Accept-Encoding": "gzip"})
        assert r.status_code == 200 and "content-encoding" not in r.headers

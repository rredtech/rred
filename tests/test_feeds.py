import feedparser

from rred.feeds import to_json, to_rss


def _cached(store, posts):
    store.save_listing("testsub", "hot", posts)
    store.add_media("https://i.redd.it/aaa111.jpeg", "c" * 64, "cc/x.jpg", "image/jpeg", ".jpg", 5)
    return store.feed(["testsub"], "hot", 50)


def test_json_media_modes(store, posts):
    feed = _cached(store, posts)
    local = to_json(["testsub"], "hot", feed, "local", "http://h:8080/", {})
    links = to_json(["testsub"], "hot", feed, "links", "http://h:8080/", {})
    img_local = local["items"][0]["media"][0]
    assert local["count"] == 6
    assert img_local["url"] == f"http://h:8080/media/{'c' * 64}.jpg" and img_local["cached"] is True
    assert links["items"][0]["media"][0]["url"] == "https://i.redd.it/aaa111.jpeg"
    # Not yet downloaded media falls back to the original URL even in local mode.
    gallery = next(i for i in local["items"] if i["id"] == "t3_gal002")
    assert gallery["media"][0]["url"] == "https://i.redd.it/g1.jpeg"


def test_rss_is_valid_and_has_media(store, posts):
    feed = _cached(store, posts)
    xml = to_rss(["testsub"], "hot", feed, "local", "http://h:8080", "http://h:8080/r/testsub.rss")
    parsed = feedparser.parse(xml)
    assert not parsed.bozo, parsed.bozo_exception
    assert parsed.feed.title == "r/testsub (hot)"
    assert len(parsed.entries) == 6
    first = parsed.entries[0]
    assert first.title == "A photo"
    assert first.link.endswith("/comments/img001/a_photo/")
    assert first.id == "t3_img001"
    assert first.enclosures[0].href == f"http://h:8080/media/{'c' * 64}.jpg"
    assert first.media_content[0]["url"] == f"http://h:8080/media/{'c' * 64}.jpg"
    assert "<img" in first.summary
    video = next(e for e in parsed.entries if e.id == "t3_vid003")
    assert "1080.mp4" in video.summary
    text = next(e for e in parsed.entries if e.id == "t3_txt004")
    assert "<b>world</b>" in text.summary


def test_control_chars_stripped_from_xml(posts):
    import xml.etree.ElementTree as ET

    from rred import compat

    posts[0].title = "bad\x0b\x1ftitle"
    ET.fromstring(to_rss(["testsub"], "hot", posts, "links", "http://h/", "http://h/self"))
    ET.fromstring(compat.atom(["testsub"], "hot", posts, "links", "http://h/", "http://h/self"))

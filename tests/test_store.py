import copy

from rred.models import Media


def test_upsert_dedupes_and_refreshes(store, posts):
    assert store.save_listing("testsub", "hot", posts, ts=1000) == 6
    updated = copy.deepcopy(posts)
    updated[0].score = 999
    assert store.save_listing("testsub", "hot", updated, ts=2000) == 0
    assert store.stats()["posts"] == 6
    assert store.stats()["feed_items"] == 6
    feed = store.feed(["testsub"], "hot", 50)
    assert next(p for p in feed if p.id == "t3_img001").score == 999


def test_same_post_in_multiple_sorts_stored_once(store, posts):
    store.save_listing("testsub", "hot", posts)
    store.save_listing("testsub", "new", posts)
    st = store.stats()
    assert st["posts"] == 6 and st["feed_items"] == 12


def test_new_feed_sorted_by_created(store, posts):
    store.save_listing("testsub", "new", list(reversed(posts)))
    ids = [p.id for p in store.feed(["testsub"], "new", 50)]
    assert ids == [p.id for p in sorted(posts, key=lambda p: -p.created_utc)]


def test_hot_feed_keeps_listing_order(store, posts):
    store.save_listing("testsub", "hot", posts)
    assert [p.id for p in store.feed(["testsub"], "hot", 50)] == [p.id for p in posts]


def test_multi_sub_and_nsfw_filter(store, posts):
    store.save_listing("testsub", "hot", posts[:3])
    other = copy.deepcopy(posts[3:])
    for p in other:
        p.sub = "other"
    store.save_listing("other", "hot", other)
    assert len(store.feed(["testsub", "other"], "hot", 50)) == 6
    assert "t3_vid003" not in {p.id for p in store.feed(["testsub"], "hot", 50, nsfw=False)}


def test_repost_dedupe_by_media_hash(store, posts):
    a, b = copy.deepcopy(posts[0]), copy.deepcopy(posts[0])
    b.id, b.media = "t3_repost", [Media("image", "https://i.redd.it/other-url.jpeg")]
    store.save_listing("testsub", "hot", [a, b])
    store.add_media("https://i.redd.it/aaa111.jpeg", "f" * 64, "ff/x.jpg", "image/jpeg", ".jpg", 10)
    store.add_media("https://i.redd.it/other-url.jpeg", "f" * 64, "ff/x.jpg", "image/jpeg", ".jpg", 10)
    assert len(store.feed(["testsub"], "hot", 50, dedupe_reposts=True)) == 1
    assert len(store.feed(["testsub"], "hot", 50, dedupe_reposts=False)) == 2
    assert store.stats()["media_files"] == 1


def test_known_media_url_reused_on_new_post(store, posts):
    store.add_media("https://i.redd.it/aaa111.jpeg", "e" * 64, "ee/x.jpg", "image/jpeg", ".jpg", 5)
    store.save_listing("testsub", "hot", posts[:1])
    assert store.feed(["testsub"], "hot", 5)[0].media[0].sha256 == "e" * 64
    assert "https://i.redd.it/aaa111.jpeg" not in [u for u, _ in store.pending_media(("image",), 0)]


def test_failed_media_not_retried_until_window(store, posts):
    store.save_listing("testsub", "hot", posts[:1])
    url = posts[0].media[0].url
    store.media_failed(url, "boom")
    assert url not in [u for u, _ in store.pending_media(("image",), retry_before=0)]
    assert url in [u for u, _ in store.pending_media(("image",), retry_before=10**12)]

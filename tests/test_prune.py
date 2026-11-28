import os
import time

from rred.prune import prune


def _with_media(settings, store, posts, ts):
    store.upsert_sub("testsub", ["hot"], 30)
    store.save_listing("testsub", "hot", posts, ts=ts)
    path = settings.media_dir / "ab" / ("ab" * 32 + ".jpg")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x" * 100)
    store.add_media(posts[0].media[0].url, "ab" * 32, "ab/" + path.name, "image/jpeg", ".jpg", 100)
    return path


def test_retention_deletes_posts_and_orphan_media(settings, store, posts):
    path = _with_media(settings, store, posts, ts=1000)
    settings.cache.retention_days = 1
    res = prune(settings, store)
    assert res["old_feed_items"] == 6 and res["posts"] == 6 and res["media_files"] == 1
    assert not path.exists()
    assert store.stats()["posts"] == 0


def test_dry_run_changes_nothing(settings, store, posts):
    path = _with_media(settings, store, posts, ts=1000)
    settings.cache.retention_days = 1
    res = prune(settings, store, dry_run=True)
    assert res["posts"] == 6
    assert path.exists() and store.stats()["posts"] == 6


def test_fresh_items_kept_and_feed_capped(settings, store, posts):
    store.upsert_sub("testsub", ["hot"], 30)
    store.save_listing("testsub", "hot", posts)
    settings.cache.max_items_per_feed = 4
    res = prune(settings, store)
    assert res["capped_feed_items"] == 2
    assert [p.id for p in store.feed(["testsub"], "hot", 50)] == [p.id for p in posts[:4]]


def test_size_cap_evicts_and_falls_back_to_links(settings, store, posts):
    import time

    path = _with_media(settings, store, posts, ts=int(time.time()))
    settings.media.max_total_gb = 50 / 1024**3
    res = prune(settings, store)
    assert res["evicted_media"] == 1 and not path.exists()
    assert store.feed(["testsub"], "hot", 1)[0].media[0].sha256 is None


def test_expired_on_demand_sub_removed(settings, store, posts):
    store.add_on_demand_sub("ondemand", "hot", 30)
    store.conn.execute("UPDATE subs SET created=0, last_request=0 WHERE name='ondemand'")
    store.save_listing("ondemand", "hot", posts)
    res = prune(settings, store)
    assert res["expired_subs"] == 1
    assert store.get_sub("ondemand") is None and store.stats()["posts"] == 0


def test_untracked_sub_items_removed_and_stray_files_swept(settings, store, posts):
    store.save_listing("ghost", "hot", posts)
    stray = settings.media_dir / "zz" / "stray.jpg"
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"1")
    fresh = settings.media_dir / "zz" / "fresh.jpg"
    fresh.write_bytes(b"1")
    os.utime(stray, (0, 0))
    res = prune(settings, store)
    assert res["orphan_feed_items"] == 6
    assert res["stray_files"] == 1 and not stray.exists() and fresh.exists()


def test_compressed_original_kept_for_sidecar(settings, store, posts):
    path = _with_media(settings, store, posts, ts=int(time.time()))
    store.conn.execute("UPDATE media SET path='../media-compressed/ab/' || sha256 || '.webp'")
    os.utime(path, (0, 0))
    prune(settings, store)
    assert path.exists()


def test_evicted_media_not_redownloaded(settings, store, posts):
    path = _with_media(settings, store, posts, ts=int(time.time()))
    settings.media.max_total_gb = 50 / 1024**3
    prune(settings, store)
    assert not path.exists()
    assert posts[0].media[0].url not in [u for u, _ in store.pending_media(("image",), 10**12)]


def test_orphan_feed_state_pruned(settings, store):
    store.record_fetch("ghost", "hot", False, None, 0, "gated")
    assert prune(settings, store)["orphan_feeds"] == 0
    store.conn.execute("UPDATE feeds SET last_attempt = last_attempt - 7200")
    assert prune(settings, store)["orphan_feeds"] == 1

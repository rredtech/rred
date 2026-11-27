import asyncio
import json
from pathlib import Path

import feedparser
import pytest
from fastapi.testclient import TestClient

from rred.api import create_app
from rred.parser import parse_subreddit
from rred.prune import prune
from rred.service import Service
from rred.store import Store

from .conftest import stub_media

ICON = "https://styles.redditmedia.com/t5_test/styles/communityIcon_abc.png?width=128&s=1"
BANNER = "https://styles.redditmedia.com/t5_test/styles/bannerBackgroundImage_xyz.png?width=1448&s=2"

# Every key Reddit's real /r/pics/about.json returned (archived June 2023).
REDDIT_T5_KEYS = {
    "accept_followers", "accounts_active", "accounts_active_is_fuzzed", "active_user_count", "advertiser_category",
    "all_original_content", "allow_chat_post_creation", "allow_discovery", "allow_galleries", "allow_images",
    "allow_polls", "allow_prediction_contributors", "allow_predictions", "allow_predictions_tournament",
    "allow_talks", "allow_videogifs", "allow_videos", "allowed_media_in_comments", "banner_background_color",
    "banner_background_image", "banner_img", "banner_size", "can_assign_link_flair", "can_assign_user_flair",
    "collapse_deleted_comments", "comment_contribution_settings", "comment_score_hide_mins", "community_icon",
    "community_reviewed", "content_category", "created", "created_utc", "description", "description_html",
    "disable_contributor_requests", "display_name", "display_name_prefixed", "emojis_custom_size",
    "emojis_enabled", "free_form_reports", "has_menu_widget", "header_img", "header_size", "header_title",
    "hide_ads", "icon_img", "icon_size", "id", "is_chat_post_feature_enabled", "is_crosspostable_subreddit",
    "is_enrolled_in_new_modmail", "key_color", "lang", "link_flair_enabled", "link_flair_position",
    "mobile_banner_image", "name", "notification_level", "original_content_tag_enabled", "over18",
    "prediction_leaderboard_entry_type", "primary_color", "public_description", "public_description_html",
    "public_traffic", "quarantine", "restrict_commenting", "restrict_posting", "should_archive_posts",
    "should_show_media_in_comments_setting", "show_media", "show_media_preview", "spoilers_enabled",
    "submission_type", "submit_link_label", "submit_text", "submit_text_html", "submit_text_label",
    "subreddit_type", "subscribers", "suggested_comment_sort", "title", "url", "user_can_flair_in_sr",
    "user_flair_background_color", "user_flair_css_class", "user_flair_enabled_in_sr", "user_flair_position",
    "user_flair_richtext", "user_flair_template_id", "user_flair_text", "user_flair_text_color",
    "user_flair_type", "user_has_favorited", "user_is_banned", "user_is_contributor", "user_is_moderator",
    "user_is_muted", "user_is_subscriber", "user_sr_flair_enabled", "user_sr_theme_enabled",
    "whitelist_status", "wiki_enabled", "wls",
}


@pytest.fixture
def svc(settings, fake_chain):
    s = Service(settings, store=Store(settings.db_path), chain=fake_chain)
    stub_media(s)
    return s


@pytest.fixture
def client(svc):
    with TestClient(create_app(svc, background=False)) as c:
        yield c


def test_parse_subreddit(listing_html):
    info = parse_subreddit(listing_html)
    assert info.name == "TestSub"  # display casing from page data
    assert info.title == "The Test Subreddit"
    assert info.description == "A place for tests & fixtures.\n\nSecond paragraph."
    assert info.subreddit_id == "t5_test"
    assert info.icon_url == ICON and info.banner_url == BANNER
    assert (info.weekly_active_users, info.weekly_contributions) == (12345, 678)
    assert parse_subreddit("<html><shreddit-app></shreddit-app></html>") is None


def test_icon_cached_banner_never_downloaded(svc):
    asyncio.run(svc.refresh("testsub", "hot", download="none"))
    assert svc.store.pending_icons(10**12) == [(ICON, ICON)]
    asyncio.run(svc.media.run_pending())
    info = svc.store.get_sub_info("testsub")
    assert info.icon_sha and info.icon_ext == ".jpg"
    assert info.banner_url == BANNER
    downloaded = {r["url"] for r in svc.store.q("SELECT url FROM media_urls")}
    assert ICON in downloaded and BANNER not in downloaded


def test_icon_kept_across_refresh_and_reset_when_url_changes(svc):
    asyncio.run(svc.refresh("testsub", "hot", download="wait"))
    sha = svc.store.get_sub_info("testsub").icon_sha
    asyncio.run(svc.refresh("testsub", "new", download="none"))
    assert svc.store.get_sub_info("testsub").icon_sha == sha
    info = svc.store.get_sub_info("testsub")
    info.icon_url = ICON + "&v=2"
    svc.store.save_sub_info("testsub", info)
    assert svc.store.get_sub_info("testsub").icon_sha is None


def test_prune_keeps_icon_and_drops_info_with_sub(svc):
    svc.store.upsert_sub("testsub", ["hot"], 30)
    asyncio.run(svc.refresh("testsub", "hot", download="wait"))
    icon_path = svc.media.root / svc.store.media_by_sha(svc.store.get_sub_info("testsub").icon_sha)["path"]
    prune(svc.cfg, svc.store)
    assert icon_path.exists() and svc.store.get_sub_info("testsub").icon_sha
    svc.store.remove_sub("testsub")
    prune(svc.cfg, svc.store)
    assert svc.store.get_sub_info("testsub") is None and not icon_path.exists()


def test_about_json_matches_reddit_keys(client, svc):
    r = client.get("/r/testsub/about.json?raw_json=1")
    assert r.status_code == 200
    body = r.json()
    assert body["kind"] == "t5"
    d = body["data"]
    assert REDDIT_T5_KEYS <= set(d), REDDIT_T5_KEYS - set(d)
    assert d["display_name"] == "TestSub" and d["display_name_prefixed"] == "r/TestSub"
    assert d["title"] == "The Test Subreddit" and d["name"] == "t5_test" and d["id"] == "test"
    assert d["public_description"].startswith("A place for tests & fixtures.")
    assert d["public_description_html"].startswith('<!-- SC_OFF --><div class="md"><p>A place for tests &amp;')
    assert d["community_icon"] == d["icon_img"] == ICON  # not downloaded yet -> original URL
    assert d["banner_background_image"] == BANNER and d["url"] == "/r/TestSub/"
    assert d["weekly_active_users"] == 12345
    asyncio.run(svc.media.run_pending())
    d = client.get("/r/testsub/about/.json").json()["data"]
    assert "/media/" in d["community_icon"] and d["icon_size"] is None
    assert "&amp;" in client.get("/r/testsub/about.json").json()["data"]["banner_background_image"]


def test_about_unknown_sub_fetches_on_demand(client, svc):
    assert client.get("/r/othersub/about.json").status_code == 200
    assert svc.chain.fake.calls[-1] == "https://www.reddit.com/r/othersub/hot/"
    svc.chain.fake.mode = "gated"
    r = client.get("/r/gatedsub/about.json")
    assert r.status_code == 404 and r.json() == {"message": "Not Found", "error": 404}


def test_about_refetches_tracked_sub_without_header(client, svc, listing_html):
    svc.store.upsert_sub("nohead", ["hot"], 30)
    svc.chain.fake.html = listing_html.replace("shreddit-subreddit-header", "x-gone")
    asyncio.run(svc.refresh("nohead", "hot", download="none"))
    svc.store.conn.execute("UPDATE feeds SET last_attempt = last_attempt - 120")
    svc.chain.fake.html = listing_html
    calls = len(svc.chain.fake.calls)
    assert client.get("/r/nohead/about.json").status_code == 200
    assert len(svc.chain.fake.calls) == calls + 1


def test_atom_header_like_reddit(client, svc):
    client.get("/r/testsub/.json")
    asyncio.run(svc.media.run_pending())
    raw = client.get("/r/testsub/.rss").text
    # Same element order as Reddit's feed header.
    order = [raw.index(t) for t in ('<link rel="alternate"', "<logo>", "<subtitle>", "<title>")]
    assert order == sorted(order)
    f = feedparser.parse(raw.encode())
    assert f.feed.title == "The Test Subreddit"
    assert f.feed.subtitle.startswith("A place for tests & fixtures.")
    assert "/media/" in f.feed.logo
    assert feedparser.parse(client.get("/r/testsub/new/.rss").content).feed.title == "newest submissions : TestSub"
    # Multi-sub feeds have no single header.
    assert "<logo>" not in client.get("/r/testsub+othersub/.rss").text


def test_native_feeds_include_info(client):
    body = client.get("/api/r/testsub.json").json()
    info = body["subreddit_info"]
    assert info["title"] == "The Test Subreddit" and info["banner"] == BANNER and info["weekly_active_users"] == 12345
    f = feedparser.parse(client.get("/api/r/testsub.rss").content)
    assert not f.bozo and f.feed.subtitle.startswith("A place for tests") and f.feed.image.href
    assert client.get("/api/r/testsub+othersub.json").json()["subreddit_info"] is None

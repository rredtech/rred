from rred.parser import PageState, classify, parse_listing


def by_id(posts):
    return {p.id: p for p in posts}


def test_parses_all_post_types(listing_html):
    posts, next_url = parse_listing(listing_html)
    assert [p.post_type for p in posts] == ["image", "gallery", "video", "text", "link", "crosspost"]
    assert next_url.startswith("https://www.reddit.com/svc/shreddit/community-more-posts/hot/?after=")
    assert "&name=testsub" in next_url


def test_image_post_fields(posts):
    p = by_id(posts)["t3_img001"]
    assert p.title == "A photo"
    assert p.author == "alice"
    assert p.sub == "testsub"
    assert p.permalink == "https://www.reddit.com/r/testsub/comments/img001/a_photo/"
    assert p.score == 345 and p.comments == 12
    assert p.flair == "OC"
    assert p.created_utc == 1795790993
    assert (p.author_id, p.subreddit_id, p.upvote_ratio) == ("t2_alice", "t5_test", 0.97)
    assert [(m.kind, m.url) for m in p.media] == [("image", "https://i.redd.it/aaa111.jpeg")]


def test_gallery_prefers_full_res_and_handles_lazy(posts):
    urls = [m.url for m in by_id(posts)["t3_gal002"].media]
    assert urls == ["https://i.redd.it/g1.jpeg", "https://i.redd.it/g2.jpeg",
                    "https://preview.redd.it/x-v0-g3.jpeg?width=1080"]


def test_video_picks_highest_mp4_and_poster(posts):
    p = by_id(posts)["t3_vid003"]
    assert p.nsfw is True
    assert [(m.kind, m.url) for m in p.media] == [
        ("thumbnail", "https://external-preview.redd.it/poster333.png"),
        ("video", "https://packaged-media.redd.it/vvv333/1080.mp4"),
    ]
    assert (p.media[1].width, p.media[1].height, p.media[1].duration) == (608, 1080, 5)


def test_text_body_and_empty_score(posts):
    p = by_id(posts)["t3_txt004"]
    assert p.title == "Text & stuff"
    assert p.score == 0
    assert "<b>world</b>" in p.selftext_html
    assert p.media == []


def test_link_thumbnail_ignores_avatar(posts):
    p = by_id(posts)["t3_lnk005"]
    assert p.url == "https://example.com/article"
    assert [(m.kind, m.url) for m in p.media] == [("thumbnail", "https://external-preview.redd.it/thumb005.jpeg?width=140")]


def test_crosspost_media_and_relative_href(posts):
    p = by_id(posts)["t3_xp006"]
    assert p.url == "https://www.reddit.com/r/other/comments/orig/x/"
    assert [m.url for m in p.media] == ["https://i.redd.it/xp006.png"]


def test_classify_states(listing_html):
    assert classify(listing_html) == PageState.OK
    assert classify("<html></html>", "https://old.reddit.com/login/?dest=x") == PageState.LOGIN
    assert classify("<p>You've been blocked by network security.</p>") == PageState.NETWORK_BLOCK
    assert classify('<form><input name="solution"></form>') == PageState.CHALLENGE
    assert classify("<h1>Prove your humanity</h1>") == PageState.CAPTCHA
    assert classify("<shreddit-app>Mature Content. log in to confirm your age</shreddit-app>") == PageState.AGE_GATE
    assert classify("<shreddit-app></shreddit-app>") == PageState.EMPTY

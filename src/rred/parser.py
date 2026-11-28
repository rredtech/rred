"""Parses shreddit (www.reddit.com) listing and search HTML. All Reddit selectors live here."""

from __future__ import annotations

import html as html_lib
import json
import re
from datetime import datetime

from selectolax.lexbor import LexborHTMLParser, LexborNode

from .models import BASE, Media, Post, SubInfo

MORE_POSTS = "/svc/shreddit/community-more-posts/"
SEARCH_UNIT = '[data-testid="search-post-unit"], [data-testid="search-post-with-content-preview"]'
SEARCH_MARKER = 'data-testid="search-post-'


class PageState:
    OK = "ok"
    LOGIN = "login"
    NETWORK_BLOCK = "network_block"
    CHALLENGE = "challenge"
    CAPTCHA = "captcha"
    AGE_GATE = "age_gate"
    EMPTY = "empty"


def parse_listing(html: str) -> tuple[list[Post], str | None]:
    tree = LexborHTMLParser(html)
    posts = []
    for node in tree.css("shreddit-post"):
        post = parse_post(node)
        if post:
            posts.append(post)
    return posts, _next_url(tree)


def parse_search(html: str) -> list[Post]:
    """Post results of a search page. They carry no body or full media, only a preview line and thumbnail."""
    posts, seen = [], set()
    for node in LexborHTMLParser(html).css(SEARCH_UNIT):
        post = parse_search_unit(node)
        if post and post.id not in seen:
            seen.add(post.id)
            posts.append(post)
    return posts


def _tracking(node: LexborNode) -> dict:
    for tracker in node.css("search-telemetry-tracker[data-faceplate-tracking-context]"):
        try:
            ctx = json.loads(tracker.attributes.get("data-faceplate-tracking-context") or "")
        except ValueError:
            continue
        if isinstance(ctx, dict) and (ctx.get("post") or {}).get("id"):
            return ctx
    return {}


def _counters(node: LexborNode) -> dict[str, int]:
    out: dict[str, int] = {}
    row = node.css_first("[data-testid='search-counter-row']")
    for span in row.css("span") if row else []:
        num = span.css_first("faceplate-number")
        if not num:
            continue
        label = span.text(strip=True).lower()
        key = "comments" if "comment" in label else "score" if "vote" in label else None
        if key:
            out.setdefault(key, _int(num.attributes.get("number")))
    return out


def parse_search_unit(node: LexborNode) -> Post | None:
    ctx = _tracking(node)
    post, sub, profile = ctx.get("post") or {}, ctx.get("subreddit") or {}, ctx.get("profile") or {}
    pid = post.get("id") or ""
    title_link = node.css_first("a[data-testid='post-title']") or node.css_first("a[data-testid='post-title-text']")
    href = title_link.attributes.get("href") if title_link else None
    if not pid.startswith("t3_") or not href:
        return None
    permalink = _abs(href) or ""
    stamp = node.css_first("faceplate-timeago time")
    created = _ts(stamp.attributes.get("datetime")) if stamp else 0
    if not created:
        timeago = node.css_first("faceplate-timeago")
        created = _ts(timeago.attributes.get("ts")) if timeago else 0
    preview = next((" ".join(a.text().split()) for a in node.css("search-telemetry-tracker a[href]")
                    if a.attributes.get("href") == href and "data-testid" not in a.attributes
                    and "aria-label" not in a.attributes), "")
    thumb = node.css_first("faceplate-img[data-testid='search_post_thumbnail']")
    thumb_src = thumb.attributes.get("src") if thumb else None
    counts = _counters(node)
    title = post.get("title") or (title_link.attributes.get("aria-label") or "")
    m = re.match(r"/r/([^/]+)/", href)
    return Post(
        id=pid,
        sub=sub.get("name") or (m.group(1) if m else ""),
        title=title,
        author=profile.get("name"),
        permalink=permalink,
        url=permalink,
        domain=None,
        post_type="search",
        created_utc=created,
        score=counts.get("score", 0),
        comments=counts.get("comments", 0),
        nsfw=bool(post.get("nsfw")),
        spoiler=bool(post.get("spoiler")),
        selftext_html=f"<p>{html_lib.escape(preview)}</p>" if preview else None,
        author_id=profile.get("id"),
        subreddit_id=sub.get("id"),
        media=[Media("thumbnail", thumb_src)] if thumb_src else [],
    )


def parse_subreddit(html: str) -> SubInfo | None:
    """Header data: <shreddit-subreddit-header>, the <reddit-page-data> JSON and the banner CSS variable."""
    tree = LexborHTMLParser(html)
    header = tree.css_first("shreddit-subreddit-header")
    if not header:
        return None
    a = header.attributes
    info = SubInfo(
        name=a.get("name") or (a.get("prefixed-name") or "r/").split("/", 1)[1],
        title=a.get("display-name") or None,
        description=a.get("description") or None,
        subreddit_id=a.get("subreddit-id"),
        weekly_active_users=_int(a.get("weekly-active-users")) or None,
        weekly_contributions=_int(a.get("weekly-contributions")) or None,
    )
    for node in tree.css("reddit-page-data"):
        raw = node.attributes.get("data") or ""
        if '"subreddit"' not in raw:
            continue
        try:
            sr = json.loads(raw)["subreddit"]
        except (ValueError, KeyError, TypeError):
            continue
        info.icon_url = sr.get("communityIcon") or None
        info.nsfw = bool(sr.get("isNsfw"))
        info.quarantined = bool(sr.get("isQuarantined"))
        prefixed = sr.get("prefixedName") or ""
        if prefixed.lower() == f"r/{info.name}".lower():
            info.name = prefixed[2:]
        break
    for node in tree.css("[style*='--small-banner']"):
        m = re.search(r"--small-banner:\s*url\(['\"]?([^'\")]+)", node.attributes.get("style") or "")
        if m:
            info.banner_url = m.group(1)
            break
    return info


def _next_url(tree: LexborHTMLParser) -> str | None:
    for node in tree.css("faceplate-partial"):
        src = node.attributes.get("src") or ""
        if MORE_POSTS in src:
            return src if src.startswith("http") else BASE + src
    return None


def classify(html: str, final_url: str = "") -> str:
    if "<shreddit-post " in html or SEARCH_MARKER in html:
        return PageState.OK
    if "/login" in final_url:
        return PageState.LOGIN
    low = html.lower()
    if "blocked by network security" in low:
        return PageState.NETWORK_BLOCK
    if 'name="solution"' in low or ("js_challenge" in final_url and "<shreddit-app" not in low):
        return PageState.CHALLENGE
    if "prove your humanity" in low:
        return PageState.CAPTCHA
    if "confirm your age" in low or "mature content" in low:
        return PageState.AGE_GATE
    return PageState.EMPTY


def _int(v: str | None) -> int:
    try:
        return int(float(v)) if v else 0
    except ValueError:
        return 0


def _ts(v: str | None) -> int:
    if not v:
        return 0
    try:
        return int(datetime.fromisoformat(v).timestamp())
    except ValueError:
        return 0


def _abs(url: str | None) -> str | None:
    if not url:
        return None
    return BASE + url if url.startswith("/") else url


def _img_src(img: LexborNode) -> str | None:
    a = img.attributes
    return a.get("src") or a.get("data-lazy-src")


def _srcset(img: LexborNode) -> dict[int, str]:
    """Width -> URL from srcset; these are Reddit's signed preview.redd.it copies."""
    out: dict[int, str] = {}
    raw = img.attributes.get("srcset") or img.attributes.get("data-lazy-srcset") or ""
    for part in raw.split(","):
        bits = part.strip().split()
        if len(bits) == 2 and bits[1].endswith("w") and _int(bits[1][:-1]):
            out[_int(bits[1][:-1])] = bits[0]
    return out


def _best_srcset(img: LexborNode) -> str | None:
    variants = _srcset(img)
    return variants[max(variants)] if variants else _img_src(img)


def _variants(imgs: list[LexborNode]) -> dict[int, str]:
    return next((v for v in map(_srcset, imgs) if v), {})


def _is_bg(img: LexborNode) -> bool:
    return "post-background-image-filter" in (img.attributes.get("class") or "")


def _gallery(node: LexborNode) -> list[Media]:
    out = []
    for li in node.css("gallery-carousel li"):
        imgs = [i for i in li.css("img") if not _is_bg(i)]
        full = next((_img_src(i) for i in imgs if (_img_src(i) or "").startswith("https://i.redd.it/")), None)
        if not full and imgs:
            full = _best_srcset(imgs[0])
        if full:
            out.append(Media("image", full, variants=_variants(imgs)))
    return out


def _video(node: LexborNode) -> tuple[Media | None, str | None]:
    """Returns (video media with dimensions/duration, poster url)."""
    player = node.css_first("shreddit-player-2") or node.css_first("shreddit-player")
    if not player:
        return None, None
    a = player.attributes
    video = None
    raw = a.get("packaged-media-json")
    if raw:
        try:
            pm = json.loads(raw)["playbackMp4s"]
            perms = sorted(pm["permutations"], key=lambda p: p["source"]["dimensions"].get("height", 0))
            best = perms[-1]["source"]
            dims = best.get("dimensions") or {}
            video = Media("video", best["url"], width=dims.get("width"), height=dims.get("height"),
                          duration=pm.get("duration"))
        except (KeyError, IndexError, ValueError, TypeError):
            pass
    fallback = a.get("preview") or a.get("src")
    if video is None and fallback:
        video = Media("video", fallback)
    return video, a.get("poster")


def _images(node: LexborNode, content_href: str | None) -> list[Media]:
    imgs = [i for i in node.css("img.media-lightbox-img, zoomable-img img") if not _is_bg(i)]
    variants = _variants(imgs)
    if content_href and re.match(r"https://i\.redd\.it/", content_href):
        return [Media("image", content_href, variants=variants)]
    src = next((s for s in map(_img_src, imgs) if s), None)
    return [Media("image", src, variants=variants)] if src else []


def _media(node: LexborNode, post_type: str, content_href: str | None) -> list[Media]:
    out: list[Media] = []
    if post_type == "gallery":
        out = _gallery(node)
    elif post_type == "video":
        video, poster = _video(node)
        if poster:
            out.append(Media("thumbnail", poster))
        if video:
            out.append(video)
    elif post_type == "image":
        out = _images(node, content_href)
    elif post_type == "crosspost":
        video, poster = _video(node)
        if video:
            out = [Media("thumbnail", poster)] if poster else []
            out.append(video)
        else:
            out = _gallery(node) or _images(node, None)
    else:
        thumb = node.css_first("[slot=thumbnail] img")
        if thumb and _img_src(thumb):
            out.append(Media("thumbnail", _img_src(thumb)))
    seen, uniq = set(), []
    for m in out:
        if m.url not in seen:
            seen.add(m.url)
            m.idx = len(uniq)
            uniq.append(m)
    return uniq


def parse_post(node: LexborNode) -> Post | None:
    a = node.attributes
    pid = a.get("id")
    if not pid or not pid.startswith("t3_"):
        return None
    post_type = a.get("post-type") or "link"
    content_href = _abs(a.get("content-href"))
    flair_node = node.css_first("shreddit-post-flair")
    flair = flair_node.text(strip=True) if flair_node else None
    body = node.css_first("[property='schema:articleBody']")
    sub = a.get("subreddit-name") or (a.get("subreddit-prefixed-name") or "r/").split("/", 1)[1]
    try:
        ratio = float(a["upvote-ratio"]) if a.get("upvote-ratio") else None
    except ValueError:
        ratio = None
    return Post(
        id=pid,
        sub=sub,
        title=a.get("post-title") or "",
        author=a.get("author"),
        permalink=_abs(a.get("permalink")) or "",
        url=content_href,
        domain=a.get("domain"),
        post_type=post_type,
        created_utc=_ts(a.get("created-timestamp")),
        score=_int(a.get("score")),
        comments=_int(a.get("comment-count")),
        flair=flair or None,
        nsfw="nsfw" in a or "is-nsfw" in a,
        spoiler="spoiler" in a or "is-spoiler" in a,
        selftext_html=body.inner_html.strip() if body and body.inner_html else None,
        author_id=a.get("author-id"),
        subreddit_id=a.get("subreddit-id"),
        upvote_ratio=ratio,
        media=_media(node, post_type, content_href),
    )

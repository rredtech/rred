"""Reddit-compatible output: Atom feeds and Listing/t3 JSON shaped like reddit.com's."""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from .feeds import media_url, xml_safe
from .models import BASE, Media, Post, SubInfo, split_sort_key

FEED_TITLES = {
    "hot": "{sub}",
    "new": "newest submissions : {sub}",
    "top": "top scoring links : {sub}",
    "rising": "rising threads : {sub}",
    "controversial": "most controversial links : {sub}",
}
POST_HINTS = {"image": "image", "video": "hosted:video", "link": "link"}
REDDIT_MIME = {"image/jpeg": "image/jpg"}
_esc = lambda s: html.escape(str(s), quote=True)  # noqa: E731


def _iso(ts: int | float | None) -> str:
    dt = datetime.fromtimestamp(ts, timezone.utc) if ts else datetime.now(timezone.utc)
    return dt.replace(microsecond=0).isoformat()


def _rel(url: str) -> str:
    return url[len(BASE):] if url.startswith(BASE) else url


def _media_id(m: Media) -> str:
    """Reddit media id: the file stem, e.g. i.redd.it/abc123.jpeg or preview.redd.it/slug-v0-abc123.jpeg."""
    stem = urlparse(m.url).path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return stem.rsplit("-v0-", 1)[-1] or (m.sha256 or "")[:13]


def _md(post: Post) -> str | None:
    if not post.selftext_html:
        return None
    return f'<!-- SC_OFF --><div class="md">{post.selftext_html}</div><!-- SC_ON -->'


def _plain(fragment: str | None) -> str:
    if not fragment:
        return ""
    text = re.sub(r"</p>\s*|<br\s*/?>", "\n\n", fragment)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"[ \t]*\n[ \t]*", "\n", re.sub(r"[ \t]+", " ", text)).strip()


def _source(m: Media, mode: str, base: str) -> dict:
    return {"url": media_url(m, mode, base), "width": m.width or 0, "height": m.height or 0}


def _legacy_escape(obj):
    """Reddit escapes &, < and > in every JSON string unless raw_json=1."""
    if isinstance(obj, str):
        return obj.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if isinstance(obj, list):
        return [_legacy_escape(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _legacy_escape(v) for k, v in obj.items()}
    return obj


def thumbnail(p: Post, mode: str, base: str) -> tuple[str, Media | None]:
    m = next((x for x in p.media if x.kind == "thumbnail"), None) or next(
        (x for x in p.media if x.kind == "image"), None)
    if m:
        return media_url(m, mode, base), m
    return ("self" if p.post_type == "text" else "default"), None


def t3(p: Post, mode: str, base: str) -> dict:
    sid = p.id.removeprefix("t3_")
    images = [m for m in p.media if m.kind == "image"]
    video = next((m for m in p.media if m.kind == "video"), None)
    thumb_url, thumb = thumbnail(p, mode, base)
    is_self = p.post_type == "text"
    url = p.url or p.permalink
    if p.post_type == "image" and images:
        url = media_url(images[0], mode, base)
    author = p.author or "[deleted]"
    created = float(p.created_utc or 0)

    d: dict = {
        "approved_at_utc": None, "subreddit": p.sub, "selftext": _plain(p.selftext_html),
        "author_fullname": p.author_id, "saved": False, "mod_reason_title": None, "gilded": 0,
        "clicked": False, "title": p.title, "link_flair_richtext": [],
        "subreddit_name_prefixed": f"r/{p.sub}", "hidden": False, "pwls": 6,
        "link_flair_css_class": None, "link_flair_template_id": None, "downs": 0,
        "thumbnail_height": thumb.height if thumb else None, "top_awarded_type": None,
        "hide_score": False, "name": p.id, "quarantine": False, "link_flair_text_color": "dark",
        "upvote_ratio": p.upvote_ratio if p.upvote_ratio is not None else 1.0,
        "author_flair_background_color": None, "subreddit_type": "public", "ups": p.score,
        "total_awards_received": 0, "media_embed": {},
        "thumbnail_width": thumb.width if thumb else None, "author_flair_template_id": None,
        "is_original_content": False, "user_reports": [], "secure_media": None,
        "is_reddit_media_domain": (p.domain or "").endswith("redd.it"), "is_meta": False,
        "category": None, "secure_media_embed": {}, "link_flair_text": p.flair,
        "can_mod_post": False, "score": p.score, "approved_by": None,
        "is_created_from_ads_ui": False, "author_premium": False, "thumbnail": thumb_url,
        "edited": False, "author_flair_css_class": None, "author_flair_richtext": [],
        "gildings": {}, "content_categories": None, "is_self": is_self, "mod_note": None,
        "created": created, "link_flair_type": "text", "wls": 6, "removed_by_category": None,
        "banned_by": None, "author_flair_type": "text", "domain": p.domain or f"self.{p.sub}",
        "allow_live_comments": False, "selftext_html": _md(p), "likes": None,
        "suggested_sort": None, "banned_at_utc": None, "view_count": None, "archived": False,
        "no_follow": False, "is_crosspostable": True, "pinned": False, "over_18": p.nsfw,
        "all_awardings": [], "awarders": [], "media_only": False, "can_gild": False,
        "spoiler": p.spoiler, "locked": False, "author_flair_text": None, "treatment_tags": [],
        "visited": False, "removed_by": None, "num_reports": None, "distinguished": None,
        "subreddit_id": p.subreddit_id, "author_is_blocked": False, "mod_reason_by": None,
        "removal_reason": None, "link_flair_background_color": "", "id": sid,
        "is_robot_indexable": True, "report_reasons": None, "author": author,
        "discussion_type": None, "num_comments": p.comments, "send_replies": True,
        "contest_mode": False, "mod_reports": [], "author_patreon_flair": False,
        "author_flair_text_color": None, "permalink": _rel(p.permalink), "stickied": False,
        "url": url, "subreddit_subscribers": 0, "created_utc": created, "num_crossposts": 0,
        "media": None, "is_video": False,
    }
    if not is_self:
        d["url_overridden_by_dest"] = url
    if p.post_type in POST_HINTS and (p.post_type != "link" or thumb):
        d["post_hint"] = POST_HINTS[p.post_type]

    preview_src = images[0] if images else thumb
    if preview_src:
        # Only one size is cached; it doubles as the single resolution since clients often index resolutions.
        src = _source(preview_src, mode, base)
        d["preview"] = {
            "images": [{"source": src, "resolutions": [dict(src)], "variants": {},
                        "id": _media_id(preview_src)}],
            "enabled": p.post_type == "image",
        }

    if p.post_type == "gallery" and images:
        d["is_gallery"] = True
        d["gallery_data"] = {"items": [{"media_id": _media_id(m), "id": i} for i, m in enumerate(images)]}
        d["media_metadata"] = {}
        for m in images:
            mime = REDDIT_MIME.get(m.mime or "", m.mime or "image/jpg")
            src = {"y": m.height or 0, "x": m.width or 0}
            if mime == "image/gif":
                src["gif"] = media_url(m, mode, base)
            else:
                src["u"] = media_url(m, mode, base)
            previews = [{"y": src["y"], "x": src["x"], "u": media_url(m, mode, base)}]
            d["media_metadata"][_media_id(m)] = {
                "status": "valid", "e": "AnimatedImage" if mime == "image/gif" else "Image",
                "m": mime, "p": previews, "s": src, "id": _media_id(m),
            }

    if video:
        vurl = media_url(video, mode, base)
        rv = {
            "bitrate_kbps": None, "fallback_url": vurl, "has_audio": True,
            "height": video.height or 0, "width": video.width or 0, "scrubber_media_url": vurl,
            "dash_url": None, "duration": int(video.duration or 0), "hls_url": None,
            "is_gif": False, "transcoding_status": "completed",
        }
        d["is_video"] = p.post_type == "video"
        d["media"] = d["secure_media"] = {"reddit_video": rv}

    if p.post_type == "crosspost" and p.url:
        m = re.search(r"/comments/([a-z0-9]+)", p.url)
        if m:
            d["crosspost_parent"] = f"t3_{m.group(1)}"
    return d


def listing(posts: list[Post], more: bool, mode: str, base: str, raw_json: bool) -> dict:
    out = {
        "kind": "Listing",
        "data": {
            "after": posts[-1].id if more and posts else None,
            "dist": len(posts),
            "modhash": "",
            "geo_filter": "",
            "children": [{"kind": "t3", "data": t3(p, mode, base)} for p in posts],
            "before": None,
        },
    }
    return out if raw_json else _legacy_escape(out)


def _md_block(text: str | None) -> str | None:
    if not text:
        return None
    paras = "".join(f"<p>{html.escape(p)}</p>" for p in re.split(r"\n\s*\n", text.strip()) if p.strip())
    return f'<!-- SC_OFF --><div class="md">{paras}</div><!-- SC_ON -->'


def about(info: SubInfo, mode: str, base: str, raw_json: bool) -> dict:
    """Reddit's /r/{sub}/about.json (kind t5). Fields not on the page get Reddit's neutral defaults."""
    sid = (info.subreddit_id or "").removeprefix("t5_")
    icon = icon_url(info, mode, base)
    icon_size = [info.icon_width, info.icon_height] if info.icon_width else None
    desc_html = _md_block(info.description)
    d = {
        "user_flair_background_color": None, "submit_text_html": None, "restrict_posting": False,
        "user_is_banned": None, "free_form_reports": True, "wiki_enabled": None, "user_is_muted": None,
        "user_can_flair_in_sr": None, "display_name": info.name, "header_img": None,
        "title": info.title or info.name, "allow_galleries": True, "icon_size": icon_size,
        "primary_color": "", "active_user_count": None, "icon_img": icon,
        "display_name_prefixed": f"r/{info.name}", "accounts_active": None, "public_traffic": False,
        "subscribers": None, "user_flair_richtext": [], "name": info.subreddit_id, "quarantine": info.quarantined,
        "hide_ads": False, "prediction_leaderboard_entry_type": None, "emojis_enabled": False,
        "advertiser_category": "", "public_description": info.description or "",
        "comment_score_hide_mins": 0, "allow_predictions": False, "user_has_favorited": None,
        "user_flair_template_id": None, "community_icon": icon,
        "banner_background_image": info.banner_url or "", "original_content_tag_enabled": False,
        "community_reviewed": True, "submit_text": "", "description_html": desc_html,
        "spoilers_enabled": True, "comment_contribution_settings": {"allowed_media_types": None},
        "allow_talks": False, "header_size": None, "user_flair_position": "right",
        "all_original_content": False, "has_menu_widget": False, "is_enrolled_in_new_modmail": None,
        "key_color": "", "can_assign_user_flair": False, "created": None, "wls": 6,
        "show_media_preview": True, "submission_type": "any", "user_is_subscriber": None,
        "allowed_media_in_comments": [], "allow_videogifs": True, "should_archive_posts": True,
        "user_flair_type": "text", "allow_polls": True, "collapse_deleted_comments": False,
        "emojis_custom_size": None, "public_description_html": desc_html, "allow_videos": True,
        "is_crosspostable_subreddit": True, "notification_level": None,
        "should_show_media_in_comments_setting": True, "can_assign_link_flair": False,
        "accounts_active_is_fuzzed": False, "allow_prediction_contributors": False,
        "submit_text_label": "", "link_flair_position": "", "user_sr_flair_enabled": None,
        "user_flair_enabled_in_sr": False, "allow_chat_post_creation": False, "allow_discovery": True,
        "accept_followers": True, "user_sr_theme_enabled": True, "link_flair_enabled": False,
        "disable_contributor_requests": False, "subreddit_type": "public", "suggested_comment_sort": None,
        "banner_img": "", "user_flair_text": None, "banner_background_color": "", "show_media": True,
        "id": sid, "user_is_moderator": None, "over18": info.nsfw, "header_title": "",
        "description": info.description or "", "is_chat_post_feature_enabled": False,
        "submit_link_label": "", "user_flair_text_color": None, "restrict_commenting": False,
        "user_flair_css_class": None, "allow_images": True, "lang": "en", "whitelist_status": "all_ads",
        "url": f"/r/{info.name}/", "created_utc": None, "banner_size": None,
        "mobile_banner_image": "", "user_is_contributor": None, "allow_predictions_tournament": False,
        "content_category": None,
        # Not in Reddit's schema: today's site shows weekly stats instead of subscriber counts.
        "weekly_active_users": info.weekly_active_users,
        "weekly_contributions": info.weekly_contributions,
    }
    out = {"kind": "t5", "data": d}
    return out if raw_json else _legacy_escape(out)


def _entry_content(p: Post, mode: str, base: str) -> str:
    author = p.author or "[deleted]"
    submitted = (f' &#32; submitted by &#32; <a href="{BASE}/user/{_esc(author)}"> /u/{_esc(author)} </a> <br/>')
    if p.post_type == "text":
        link = p.permalink
        body = _md(p) or ""
        return (f'{body}{submitted} <span><a href="{_esc(link)}">[link]</a></span> &#32; '
                f'<span><a href="{_esc(p.permalink)}">[comments]</a></span>').lstrip()
    images = [m for m in p.media if m.kind == "image"]
    link = media_url(images[0], mode, base) if p.post_type == "image" and images else (p.url or p.permalink)
    thumb_url, thumb = thumbnail(p, mode, base)
    img = (f'<a href="{_esc(p.permalink)}"> <img src="{_esc(thumb_url)}" alt="{_esc(p.title)}" '
           f'title="{_esc(p.title)}" /> </a>' if thumb else "")
    return (f'<table> <tr><td> {img} </td><td>{submitted} <span><a href="{_esc(link)}">[link]</a></span> '
            f'&#32; <span><a href="{_esc(p.permalink)}">[comments]</a></span> </td></tr></table>')


def icon_url(info: SubInfo, mode: str, base: str) -> str:
    if not info.icon_url:
        return ""
    return media_url(Media("image", info.icon_url, sha256=info.icon_sha, ext=info.icon_ext), mode, base)


def atom(subs: list[str], key: str, posts: list[Post], mode: str, base: str, self_url: str,
         info: SubInfo | None = None) -> bytes:
    sort, _ = split_sort_key(key)
    name = info.name if info else (posts[0].sub if len(subs) == 1 and posts else "+".join(subs))
    path = f"/r/{name}/" + ("" if sort == "hot" else f"{sort}/")
    # Reddit titled hot feeds with the subreddit's own title ("Reddit Pics") and other sorts by name.
    title = info.title if info and info.title and sort == "hot" else FEED_TITLES.get(sort, "{sub}").format(sub=name)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">',
        f'<category term="{_esc(name)}" label="r/{_esc(name)}"/>',
        f"<updated>{_iso(None)}</updated>",
        "<icon>https://www.redditstatic.com/icon.png/</icon>",
        f"<id>{_esc(path)}.rss</id>",
        f'<link rel="self" href="{_esc(self_url)}" type="application/atom+xml" />',
        f'<link rel="alternate" href="{_esc(BASE + path)}" type="text/html" />',
    ]
    if info and info.icon_url:
        parts.append(f"<logo>{_esc(icon_url(info, mode, base))}</logo>")
    if info and info.description:
        parts.append(f"<subtitle>{_esc(info.description)}</subtitle>")
    parts.append(f"<title>{_esc(title)}</title>")
    for p in posts:
        thumb_url, thumb = thumbnail(p, mode, base)
        entry = ["<entry>"]
        if p.author:
            entry.append(f"<author><name>/u/{_esc(p.author)}</name>"
                         f"<uri>{BASE}/user/{_esc(p.author)}</uri></author>")
        entry += [
            f'<category term="{_esc(p.sub)}" label="r/{_esc(p.sub)}"/>',
            f'<content type="html">{_esc(_entry_content(p, mode, base))}</content>',
            f"<id>{_esc(p.id)}</id>",
        ]
        if thumb:
            entry.append(f'<media:thumbnail url="{_esc(thumb_url)}" />')
        entry += [
            f'<link href="{_esc(p.permalink)}" />',
            f"<updated>{_iso(p.created_utc)}</updated>",
            f"<published>{_iso(p.created_utc)}</published>",
            f"<title>{_esc(p.title)}</title>",
            "</entry>",
        ]
        parts.append("".join(entry))
    parts.append("</feed>")
    return xml_safe("".join(parts).encode("utf-8"))

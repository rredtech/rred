from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import format_datetime

from .models import BASE, Media, Post, SubInfo

MEDIA_NS = "http://search.yahoo.com/mrss/"
ATOM_NS = "http://www.w3.org/2005/Atom"
ET.register_namespace("media", MEDIA_NS)
ET.register_namespace("atom", ATOM_NS)
# C0 control characters are illegal in XML 1.0; UTF-8 never uses these bytes inside multibyte sequences.
XML_ILLEGAL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def xml_safe(body: bytes) -> bytes:
    return XML_ILLEGAL.sub(b"", body)


def media_url(m: Media, mode: str, base_url: str) -> str:
    if mode == "local" and m.sha256:
        return f"{base_url.rstrip('/')}/media/{m.sha256}{m.ext or ''}"
    return m.url


def _medium(m: Media) -> str:
    return "video" if m.kind == "video" else "image"


def post_dict(p: Post, mode: str, base_url: str) -> dict:
    return {
        "id": p.id,
        "subreddit": p.sub,
        "title": p.title,
        "author": p.author,
        "permalink": p.permalink,
        "url": p.url,
        "domain": p.domain,
        "type": p.post_type,
        "created_utc": p.created_utc,
        "created": datetime.fromtimestamp(p.created_utc, timezone.utc).isoformat() if p.created_utc else None,
        "score": p.score,
        "comments": p.comments,
        "flair": p.flair,
        "nsfw": p.nsfw,
        "spoiler": p.spoiler,
        "selftext_html": p.selftext_html,
        "upvote_ratio": p.upvote_ratio,
        "media": [
            {"kind": m.kind, "url": media_url(m, mode, base_url), "original_url": m.url,
             "cached": bool(m.sha256), "mime": m.mime, "width": m.width, "height": m.height,
             "duration": m.duration}
            for m in p.media
        ],
    }


def icon_media(info: SubInfo) -> Media | None:
    if not info.icon_url:
        return None
    return Media("image", info.icon_url, sha256=info.icon_sha, ext=info.icon_ext,
                 width=info.icon_width, height=info.icon_height)


def info_dict(info: SubInfo | None, mode: str, base_url: str) -> dict | None:
    if not info:
        return None
    icon = icon_media(info)
    return {
        "name": info.name, "title": info.title, "description": info.description,
        "id": info.subreddit_id, "icon": media_url(icon, mode, base_url) if icon else None,
        "icon_cached": bool(info.icon_sha), "banner": info.banner_url,
        "weekly_active_users": info.weekly_active_users, "weekly_contributions": info.weekly_contributions,
        "nsfw": info.nsfw, "quarantined": info.quarantined, "updated": info.updated,
    }


def to_json(subs: list[str], sort: str, posts: list[Post], mode: str, base_url: str, meta: dict,
            info: SubInfo | None = None) -> dict:
    return {
        "subreddit": "+".join(subs),
        "sort": sort,
        "generated": datetime.now(timezone.utc).isoformat(),
        "subreddit_info": info_dict(info, mode, base_url),
        **meta,
        "count": len(posts),
        "items": [post_dict(p, mode, base_url) for p in posts],
    }


def _description(p: Post, mode: str, base_url: str) -> str:
    e = html.escape
    parts: list[str] = []
    for m in p.media:
        u = e(media_url(m, mode, base_url))
        if m.kind == "video":
            parts.append(f'<p><video controls src="{u}"></video><br><a href="{u}">video</a></p>')
        elif m.kind == "thumbnail" and any(x.kind == "video" for x in p.media):
            continue
        else:
            parts.append(f'<p><img src="{u}" alt=""/></p>')
    if p.selftext_html:
        parts.append(p.selftext_html)
    if p.url and p.post_type in ("link", "crosspost") and p.url != p.permalink:
        parts.append(f'<p><a href="{e(p.url)}">{e(p.domain or p.url)}</a></p>')
    author = f'<a href="{BASE}/user/{e(p.author)}">u/{e(p.author)}</a>' if p.author else "[deleted]"
    parts.append(
        f'<p>submitted by {author} to <a href="{BASE}/r/{e(p.sub)}">r/{e(p.sub)}</a> · '
        f'{p.score} points · <a href="{e(p.permalink)}">{p.comments} comments</a></p>'
    )
    return "\n".join(parts)


def to_rss(subs: list[str], sort: str, posts: list[Post], mode: str, base_url: str, self_url: str,
           info: SubInfo | None = None) -> bytes:
    name = info.name if info else "+".join(subs)
    rss = ET.Element("rss", {"version": "2.0"})
    ch = ET.SubElement(rss, "channel")
    ET.SubElement(ch, "title").text = f"r/{name} ({sort})" + (f" · {info.title}" if info and info.title else "")
    ET.SubElement(ch, "link").text = f"{BASE}/r/{name}/"
    ET.SubElement(ch, "description").text = (info.description if info and info.description
                                             else f"Cached {sort} posts from r/{name}")
    icon = icon_media(info) if info else None
    if icon:
        img = ET.SubElement(ch, "image")
        ET.SubElement(img, "url").text = media_url(icon, mode, base_url)
        ET.SubElement(img, "title").text = f"r/{name} ({sort})" + (f" · {info.title}" if info.title else "")
        ET.SubElement(img, "link").text = f"{BASE}/r/{name}/"
    ET.SubElement(ch, "lastBuildDate").text = format_datetime(datetime.now(timezone.utc))
    ET.SubElement(ch, "generator").text = "rred"
    ET.SubElement(ch, f"{{{ATOM_NS}}}link", {"href": self_url, "rel": "self", "type": "application/rss+xml"})
    for p in posts:
        it = ET.SubElement(ch, "item")
        ET.SubElement(it, "title").text = p.title
        ET.SubElement(it, "link").text = p.permalink
        ET.SubElement(it, "guid", {"isPermaLink": "false"}).text = p.id
        if p.author:
            ET.SubElement(it, "author").text = f"u/{p.author}"
        if p.flair:
            ET.SubElement(it, "category").text = p.flair
        ET.SubElement(it, "comments").text = p.permalink
        if p.created_utc:
            ET.SubElement(it, "pubDate").text = format_datetime(
                datetime.fromtimestamp(p.created_utc, timezone.utc))
        ET.SubElement(it, "description").text = _description(p, mode, base_url)
        primary = next((m for m in p.media if m.kind == "image"), None) or next(
            (m for m in p.media if m.kind == "video"), None)
        if primary:
            ET.SubElement(it, "enclosure", {
                "url": media_url(primary, mode, base_url), "length": "0",
                "type": primary.mime or ("video/mp4" if primary.kind == "video" else "image/jpeg"),
            })
        for m in p.media:
            tag = "thumbnail" if m.kind == "thumbnail" else "content"
            attrs = {"url": media_url(m, mode, base_url)}
            if tag == "content":
                attrs["medium"] = _medium(m)
                if m.mime:
                    attrs["type"] = m.mime
            ET.SubElement(it, f"{{{MEDIA_NS}}}{tag}", attrs)
    return xml_safe(ET.tostring(rss, encoding="utf-8", xml_declaration=True))

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .models import Media, Post, SubInfo

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY, sub TEXT NOT NULL, title TEXT NOT NULL, author TEXT,
    permalink TEXT NOT NULL, url TEXT, domain TEXT, post_type TEXT, flair TEXT,
    nsfw INTEGER DEFAULT 0, spoiler INTEGER DEFAULT 0, selftext_html TEXT,
    score INTEGER DEFAULT 0, comments INTEGER DEFAULT 0, created_utc INTEGER,
    first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS feed_items (
    sub TEXT NOT NULL, sort TEXT NOT NULL, post_id TEXT NOT NULL,
    rank INTEGER NOT NULL, seen_at INTEGER NOT NULL,
    PRIMARY KEY (sub, sort, post_id)
);
CREATE INDEX IF NOT EXISTS ix_feed_items_post ON feed_items(post_id);
CREATE TABLE IF NOT EXISTS post_media (
    post_id TEXT NOT NULL, idx INTEGER NOT NULL, kind TEXT NOT NULL, url TEXT NOT NULL,
    sha256 TEXT, PRIMARY KEY (post_id, idx)
);
CREATE INDEX IF NOT EXISTS ix_post_media_url ON post_media(url);
CREATE INDEX IF NOT EXISTS ix_post_media_sha ON post_media(sha256);
CREATE TABLE IF NOT EXISTS media (
    sha256 TEXT PRIMARY KEY, path TEXT NOT NULL, mime TEXT, ext TEXT,
    bytes INTEGER NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS media_urls (
    url TEXT PRIMARY KEY, sha256 TEXT, failed_at INTEGER, error TEXT
);
CREATE TABLE IF NOT EXISTS subs (
    name TEXT PRIMARY KEY, sorts TEXT NOT NULL, interval_min INTEGER NOT NULL,
    scheduled INTEGER NOT NULL DEFAULT 1, from_config INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL, last_request INTEGER
);
CREATE TABLE IF NOT EXISTS feeds (
    sub TEXT NOT NULL, sort TEXT NOT NULL, last_attempt INTEGER, last_ok INTEGER,
    fail_count INTEGER NOT NULL DEFAULT 0, last_error TEXT, strategy TEXT,
    PRIMARY KEY (sub, sort)
);
CREATE TABLE IF NOT EXISTS sub_info (
    name TEXT PRIMARY KEY, display_name TEXT NOT NULL, title TEXT, description TEXT, subreddit_id TEXT,
    icon_url TEXT, icon_sha TEXT, banner_url TEXT, weekly_active_users INTEGER, weekly_contributions INTEGER,
    nsfw INTEGER NOT NULL DEFAULT 0, quarantined INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS fetch_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, sub TEXT, sort TEXT,
    strategy TEXT, ok INTEGER, n_posts INTEGER, error TEXT
);
"""

_POST_COLS = (
    "id", "sub", "title", "author", "permalink", "url", "domain", "post_type", "flair",
    "nsfw", "spoiler", "selftext_html", "score", "comments", "created_utc",
    "author_id", "subreddit_id", "upvote_ratio",
)

# Columns added after the first release; applied to existing databases on open.
MIGRATIONS = [
    ("posts", "author_id", "TEXT"),
    ("posts", "subreddit_id", "TEXT"),
    ("posts", "upvote_ratio", "REAL"),
    ("post_media", "width", "INTEGER"),
    ("post_media", "height", "INTEGER"),
    ("post_media", "duration", "REAL"),
    ("media", "width", "INTEGER"),
    ("media", "height", "INTEGER"),
    ("post_media", "fetch_url", "TEXT"),
]


def now() -> int:
    return int(time.time())


def _row_post(r: sqlite3.Row, media: list[Media]) -> Post:
    post = Post(**{k: r[k] for k in _POST_COLS}, media=media)
    post.nsfw, post.spoiler = bool(post.nsfw), bool(post.spoiler)
    return post


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            # auto_vacuum must be set before tables exist to take effect.
            self.conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=10000")
            self.conn.execute("PRAGMA foreign_keys=OFF")
            self.conn.executescript(SCHEMA)
            for table, col, typ in MIGRATIONS:
                cols = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
                if col not in cols:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")

    def close(self) -> None:
        # Waits for a prune running in a worker thread to release the connection.
        with self.lock:
            self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    def q(self, sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, tuple(args)).fetchall()

    # ---- posts / feeds ----

    def save_listing(self, sub: str, sort: str, posts: list[Post], ts: int | None = None) -> int:
        """Upsert posts (dedupe by Reddit id) and record their feed position. Returns count of new posts."""
        ts = ts or now()
        new = 0
        with self.tx() as c:
            for rank, p in enumerate(posts):
                vals = [getattr(p, k) for k in _POST_COLS]
                vals[_POST_COLS.index("nsfw")] = int(p.nsfw)
                vals[_POST_COLS.index("spoiler")] = int(p.spoiler)
                cur = c.execute(
                    f"INSERT INTO posts ({','.join(_POST_COLS)}, first_seen, last_seen) "
                    f"VALUES ({','.join('?' * len(_POST_COLS))}, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET title=excluded.title, score=excluded.score, "
                    "comments=excluded.comments, flair=excluded.flair, nsfw=excluded.nsfw, "
                    "spoiler=excluded.spoiler, selftext_html=COALESCE(excluded.selftext_html, selftext_html), "
                    "upvote_ratio=COALESCE(excluded.upvote_ratio, upvote_ratio), "
                    "author_id=COALESCE(excluded.author_id, author_id), "
                    "subreddit_id=COALESCE(excluded.subreddit_id, subreddit_id), "
                    "last_seen=excluded.last_seen RETURNING first_seen",
                    (*vals, ts, ts),
                )
                if cur.fetchone()["first_seen"] == ts:
                    new += 1
                for m in p.media:
                    known = c.execute("SELECT sha256 FROM media_urls WHERE url=?", (m.url,)).fetchone()
                    c.execute(
                        "INSERT INTO post_media (post_id, idx, kind, url, sha256, width, height, duration, fetch_url) "
                        "VALUES (?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(post_id, idx) DO UPDATE SET kind=excluded.kind, url=excluded.url, "
                        "width=excluded.width, height=excluded.height, duration=excluded.duration, "
                        "fetch_url=excluded.fetch_url, "
                        "sha256=CASE WHEN post_media.url=excluded.url THEN COALESCE(post_media.sha256, excluded.sha256) "
                        "ELSE excluded.sha256 END",
                        (p.id, m.idx, m.kind, m.url, known["sha256"] if known else None,
                         m.width, m.height, m.duration, m.fetch_url),
                    )
                c.execute(
                    "INSERT INTO feed_items (sub, sort, post_id, rank, seen_at) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(sub, sort, post_id) DO UPDATE SET rank=excluded.rank, seen_at=excluded.seen_at",
                    (sub, sort, p.id, rank, ts),
                )
        return new

    def known_ids(self, sub: str, sort: str) -> set[str]:
        return {r["post_id"] for r in self.q("SELECT post_id FROM feed_items WHERE sub=? AND sort=?", (sub, sort))}

    def feed(self, subs: list[str], sort: str, limit: int, nsfw: bool = True,
             dedupe_reposts: bool = True) -> list[Post]:
        return self.feed_page(subs, sort, limit, nsfw, dedupe_reposts)[0]

    def feed_page(self, subs: list[str], sort: str, limit: int, nsfw: bool = True,
                  dedupe_reposts: bool = True, after: str | None = None) -> tuple[list[Post], bool]:
        """One page of a feed, starting after post id `after`. Returns (posts, more_available)."""
        marks = ",".join("?" * len(subs))
        order = "p.created_utc DESC" if sort == "new" else "MAX(fi.seen_at) DESC, MIN(fi.rank) ASC"
        # Feeds are capped (max_items_per_feed), so ordering everything and slicing in Python stays cheap.
        rows = self.q(
            f"SELECT p.* FROM feed_items fi JOIN posts p ON p.id = fi.post_id "
            f"WHERE fi.sub IN ({marks}) AND fi.sort = ? {'' if nsfw else 'AND p.nsfw = 0'} "
            f"GROUP BY p.id ORDER BY {order} LIMIT 5000",
            (*subs, sort),
        )
        media = self._media_for([r["id"] for r in rows]) if dedupe_reposts else {}
        ordered: list[Post] = []
        seen_keys: set[str] = set()
        for r in rows:
            post = _row_post(r, media.get(r["id"], []))
            if dedupe_reposts:
                keys = {m.sha256 for m in post.media if m.sha256 and m.kind == "image"}
                if post.url and post.post_type == "link":
                    keys.add(post.url)
                if keys & seen_keys:
                    continue
                seen_keys |= keys
            ordered.append(post)
        start = 0
        if after:
            ids = [p.id for p in ordered]
            start = ids.index(after) + 1 if after in ids else len(ids)
        page = ordered[start:start + limit]
        if not dedupe_reposts:
            media = self._media_for([p.id for p in page])
            for p in page:
                p.media = media.get(p.id, [])
        return page, start + limit < len(ordered)

    def posts_by_ids(self, ids: list[str]) -> dict[str, Post]:
        out: dict[str, Post] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            rows = self.q(f"SELECT * FROM posts WHERE id IN ({','.join('?' * len(chunk))})", chunk)
            media = self._media_for([r["id"] for r in rows])
            out.update({r["id"]: _row_post(r, media.get(r["id"], [])) for r in rows})
        return out

    def _media_for(self, ids: list[str]) -> dict[str, list[Media]]:
        out: dict[str, list[Media]] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            rows = self.q(
                f"SELECT pm.*, m.mime, m.ext, m.width AS m_width, m.height AS m_height "
                f"FROM post_media pm LEFT JOIN media m ON m.sha256 = pm.sha256 "
                f"WHERE pm.post_id IN ({','.join('?' * len(chunk))}) ORDER BY pm.post_id, pm.idx",
                chunk,
            )
            for r in rows:
                out.setdefault(r["post_id"], []).append(Media(
                    r["kind"], r["url"], r["idx"], r["sha256"] if r["mime"] else None, r["mime"], r["ext"],
                    width=r["width"] or r["m_width"], height=r["height"] or r["m_height"], duration=r["duration"],
                ))
        return out

    # ---- media ----

    def pending_media(self, kinds: tuple[str, ...], retry_before: int, limit: int = 50) -> list[tuple[str, str]]:
        """(media url, url to download) pairs; the download URL may be a smaller preview copy."""
        marks = ",".join("?" * len(kinds))
        rows = self.q(
            f"SELECT pm.url, MAX(pm.fetch_url) AS fetch_url FROM post_media pm "
            f"LEFT JOIN media_urls mu ON mu.url = pm.url "
            f"WHERE pm.sha256 IS NULL AND pm.kind IN ({marks}) "
            f"AND (mu.url IS NULL OR (mu.sha256 IS NULL AND mu.failed_at < ? AND mu.error IS NOT 'evicted')) "
            f"GROUP BY pm.url LIMIT ?",
            (*kinds, retry_before, limit),
        )
        return [(r["url"], r["fetch_url"] or r["url"]) for r in rows]

    def pending_icons(self, retry_before: int) -> list[tuple[str, str]]:
        rows = self.q(
            "SELECT DISTINCT si.icon_url FROM sub_info si LEFT JOIN media_urls mu ON mu.url = si.icon_url "
            "WHERE si.icon_url IS NOT NULL AND si.icon_sha IS NULL "
            "AND (mu.url IS NULL OR (mu.sha256 IS NULL AND mu.failed_at < ? AND mu.error IS NOT 'evicted'))",
            (retry_before,),
        )
        return [(r["icon_url"], r["icon_url"]) for r in rows]

    # ---- subreddit header info ----

    def save_sub_info(self, key: str, info: SubInfo) -> None:
        with self.tx() as c:
            known = c.execute("SELECT sha256 FROM media_urls WHERE url=?", (info.icon_url,)).fetchone() \
                if info.icon_url else None
            c.execute(
                "INSERT INTO sub_info (name, display_name, title, description, subreddit_id, icon_url, icon_sha, "
                "banner_url, weekly_active_users, weekly_contributions, nsfw, quarantined, updated) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                "display_name=excluded.display_name, title=excluded.title, description=excluded.description, "
                "subreddit_id=excluded.subreddit_id, banner_url=excluded.banner_url, "
                "weekly_active_users=excluded.weekly_active_users, "
                "weekly_contributions=excluded.weekly_contributions, nsfw=excluded.nsfw, "
                "quarantined=excluded.quarantined, updated=excluded.updated, "
                # Keep the cached icon unless Reddit changed the icon URL.
                "icon_sha=CASE WHEN sub_info.icon_url IS excluded.icon_url THEN COALESCE(sub_info.icon_sha, excluded.icon_sha) "
                "ELSE excluded.icon_sha END, icon_url=excluded.icon_url",
                (key.lower(), info.name, info.title, info.description, info.subreddit_id, info.icon_url,
                 known["sha256"] if known else None, info.banner_url, info.weekly_active_users,
                 info.weekly_contributions, int(info.nsfw), int(info.quarantined), now()),
            )

    def get_sub_info(self, key: str) -> SubInfo | None:
        rows = self.q(
            "SELECT si.*, m.ext AS icon_ext, m.width AS icon_width, m.height AS icon_height "
            "FROM sub_info si LEFT JOIN media m ON m.sha256 = si.icon_sha WHERE si.name=?",
            (key.lower(),),
        )
        if not rows:
            return None
        r = rows[0]
        return SubInfo(
            name=r["display_name"], title=r["title"], description=r["description"],
            subreddit_id=r["subreddit_id"], icon_url=r["icon_url"], banner_url=r["banner_url"],
            weekly_active_users=r["weekly_active_users"], weekly_contributions=r["weekly_contributions"],
            nsfw=bool(r["nsfw"]), quarantined=bool(r["quarantined"]),
            # Only report a cached icon whose media row still exists.
            icon_sha=r["icon_sha"] if r["icon_ext"] is not None else None, icon_ext=r["icon_ext"],
            icon_width=r["icon_width"], icon_height=r["icon_height"], updated=r["updated"],
        )

    def media_by_sha(self, sha: str) -> sqlite3.Row | None:
        rows = self.q("SELECT * FROM media WHERE sha256=?", (sha,))
        return rows[0] if rows else None

    def add_media(self, url: str, sha: str, path: str, mime: str, ext: str, size: int,
                  width: int | None = None, height: int | None = None) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO media (sha256, path, mime, ext, bytes, created, width, height) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(sha256) DO NOTHING",
                (sha, path, mime, ext, size, now(), width, height),
            )
            c.execute(
                "INSERT INTO media_urls (url, sha256) VALUES (?,?) "
                "ON CONFLICT(url) DO UPDATE SET sha256=excluded.sha256, failed_at=NULL, error=NULL",
                (url, sha),
            )
            c.execute("UPDATE post_media SET sha256=? WHERE url=?", (sha, url))
            c.execute("UPDATE sub_info SET icon_sha=? WHERE icon_url=?", (sha, url))

    def media_without_dims(self, limit: int = 1000) -> list[sqlite3.Row]:
        return self.q("SELECT sha256, path FROM media WHERE width IS NULL AND mime LIKE 'image/%' LIMIT ?", (limit,))

    def set_media_dims(self, sha: str, width: int, height: int) -> None:
        with self.tx() as c:
            c.execute("UPDATE media SET width=?, height=? WHERE sha256=?", (width, height, sha))

    def media_failed(self, url: str, error: str) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO media_urls (url, failed_at, error) VALUES (?,?,?) "
                "ON CONFLICT(url) DO UPDATE SET failed_at=excluded.failed_at, error=excluded.error",
                (url, now(), error[:300]),
            )

    # ---- subs / feed state ----

    def upsert_sub(self, name: str, sorts: list[str], interval_min: int, scheduled: bool = True,
                   from_config: bool = False) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO subs (name, sorts, interval_min, scheduled, from_config, created) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET sorts=excluded.sorts, interval_min=excluded.interval_min, "
                "scheduled=excluded.scheduled, from_config=excluded.from_config",
                (name.lower(), json.dumps(sorts), interval_min, int(scheduled), int(from_config), now()),
            )

    def add_on_demand_sub(self, name: str, sort: str, interval_min: int) -> None:
        with self.tx() as c:
            row = c.execute("SELECT sorts, scheduled FROM subs WHERE name=?", (name,)).fetchone()
            if row is None:
                c.execute(
                    "INSERT INTO subs (name, sorts, interval_min, scheduled, created, last_request) "
                    "VALUES (?,?,?,0,?,?)",
                    (name, json.dumps([sort]), interval_min, now(), now()),
                )
            elif not row["scheduled"] and sort not in json.loads(row["sorts"]):
                c.execute("UPDATE subs SET sorts=? WHERE name=?",
                          (json.dumps([*json.loads(row["sorts"]), sort]), name))

    def remove_sub(self, name: str) -> bool:
        with self.tx() as c:
            n = c.execute("DELETE FROM subs WHERE name=?", (name.lower(),)).rowcount
            c.execute("DELETE FROM feed_items WHERE sub=?", (name.lower(),))
            c.execute("DELETE FROM sub_info WHERE name=?", (name.lower(),))
            c.execute("DELETE FROM feeds WHERE sub=?", (name.lower(),))
        return n > 0

    def get_sub(self, name: str) -> dict | None:
        rows = self.q("SELECT * FROM subs WHERE name=?", (name.lower(),))
        return _sub_dict(rows[0]) if rows else None

    def list_subs(self) -> list[dict]:
        return [_sub_dict(r) for r in self.q("SELECT * FROM subs ORDER BY name")]

    def touch_request(self, subs: list[str]) -> None:
        with self.tx() as c:
            c.executemany("UPDATE subs SET last_request=? WHERE name=?", [(now(), s) for s in subs])

    def count_new_on_demand(self, since: int) -> int:
        """New on-demand subs since `since`, including untracked names whose fetch failed."""
        return self.q(
            "SELECT COUNT(*) n FROM (SELECT name FROM subs WHERE scheduled=0 AND created>=? "
            "UNION SELECT sub FROM feeds WHERE last_attempt>=? AND sub NOT IN (SELECT name FROM subs))",
            (since, since),
        )[0]["n"]

    def feed_state(self, sub: str, sort: str) -> dict | None:
        rows = self.q("SELECT * FROM feeds WHERE sub=? AND sort=?", (sub, sort))
        return dict(rows[0]) if rows else None

    def feed_states(self) -> list[dict]:
        return [dict(r) for r in self.q("SELECT * FROM feeds ORDER BY sub, sort")]

    def record_fetch(self, sub: str, sort: str, ok: bool, strategy: str | None, n: int,
                     error: str | None = None) -> None:
        ts = now()
        with self.tx() as c:
            if ok:
                c.execute(
                    "INSERT INTO feeds (sub, sort, last_attempt, last_ok, fail_count, last_error, strategy) "
                    "VALUES (?,?,?,?,0,NULL,?) ON CONFLICT(sub, sort) DO UPDATE SET last_attempt=excluded.last_attempt, "
                    "last_ok=excluded.last_ok, fail_count=0, last_error=NULL, strategy=excluded.strategy",
                    (sub, sort, ts, ts, strategy),
                )
            else:
                c.execute(
                    "INSERT INTO feeds (sub, sort, last_attempt, fail_count, last_error) VALUES (?,?,?,1,?) "
                    "ON CONFLICT(sub, sort) DO UPDATE SET last_attempt=excluded.last_attempt, "
                    "fail_count=fail_count+1, last_error=excluded.last_error",
                    (sub, sort, ts, (error or "")[:500]),
                )
            c.execute(
                "INSERT INTO fetch_log (ts, sub, sort, strategy, ok, n_posts, error) VALUES (?,?,?,?,?,?,?)",
                (ts, sub, sort, strategy, int(ok), n, (error or None) and error[:500]),
            )

    def stats(self) -> dict:
        one = lambda sql: self.q(sql)[0][0]  # noqa: E731
        return {
            "posts": one("SELECT COUNT(*) FROM posts"),
            "feed_items": one("SELECT COUNT(*) FROM feed_items"),
            "subs": one("SELECT COUNT(*) FROM subs"),
            "scheduled_subs": one("SELECT COUNT(*) FROM subs WHERE scheduled=1"),
            "media_files": one("SELECT COUNT(*) FROM media"),
            "media_bytes": one("SELECT COALESCE(SUM(bytes),0) FROM media"),
            "media_pending": one("SELECT COUNT(DISTINCT url) FROM post_media WHERE sha256 IS NULL"),
            "media_failed": one("SELECT COUNT(*) FROM media_urls WHERE sha256 IS NULL"),
            "subreddit_icons": one("SELECT COUNT(*) FROM sub_info WHERE icon_sha IS NOT NULL"),
            "db_bytes": Path(self.path).stat().st_size if Path(self.path).exists() else 0,
        }


def _sub_dict(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["sorts"] = json.loads(d["sorts"])
    d["scheduled"] = bool(d["scheduled"])
    d["from_config"] = bool(d["from_config"])
    return d

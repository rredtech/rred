from __future__ import annotations

import logging
import os
from pathlib import Path

from .config import Settings
from .store import Store, now

log = logging.getLogger(__name__)


def prune(settings: Settings, store: Store, dry_run: bool = False) -> dict:
    """Apply retention rules. In dry-run everything happens inside a rolled-back transaction."""
    cfg = settings.cache
    ts = now()
    cutoff = ts - int(cfg.retention_days * 86400)
    sub_cutoff = ts - int(settings.on_demand.expire_days * 86400)
    max_bytes = int(settings.media.max_total_gb * 1024**3)
    media_root = settings.media_dir
    counts: dict[str, int] = {}
    doomed_files: list[Path] = []

    with store.lock:
        c = store.conn
        c.execute("BEGIN IMMEDIATE")
        try:
            expired = [r["name"] for r in c.execute(
                "SELECT name FROM subs WHERE scheduled=0 AND COALESCE(last_request, created) < ?", (sub_cutoff,))]
            for name in expired:
                c.execute("DELETE FROM subs WHERE name=?", (name,))
                c.execute("DELETE FROM feeds WHERE sub=?", (name,))
            counts["expired_subs"] = len(expired)
            # Items of subs removed from config/CLI.
            counts["orphan_feed_items"] = c.execute(
                "DELETE FROM feed_items WHERE sub NOT IN (SELECT name FROM subs)").rowcount
            # Fetch state of untracked names (failed on-demand requests), kept an hour for backoff and rate limits.
            counts["orphan_feeds"] = c.execute(
                "DELETE FROM feeds WHERE sub NOT IN (SELECT name FROM subs) AND COALESCE(last_attempt, 0) < ?",
                (ts - 3600,)).rowcount
            counts["sub_info"] = c.execute(
                "DELETE FROM sub_info WHERE name NOT IN (SELECT name FROM subs)").rowcount
            counts["old_feed_items"] = c.execute("DELETE FROM feed_items WHERE seen_at < ?", (cutoff,)).rowcount
            counts["capped_feed_items"] = c.execute(
                """DELETE FROM feed_items WHERE rowid IN (
                     SELECT rowid FROM (
                       SELECT rowid, ROW_NUMBER() OVER (PARTITION BY sub, sort ORDER BY seen_at DESC, rank ASC) rn
                       FROM feed_items) WHERE rn > ?)""",
                (cfg.max_items_per_feed,),
            ).rowcount
            counts["posts"] = c.execute(
                "DELETE FROM posts WHERE id NOT IN (SELECT post_id FROM feed_items)").rowcount
            c.execute("DELETE FROM post_media WHERE post_id NOT IN (SELECT id FROM posts)")

            # Size cap: evict oldest media; posts fall back to original links.
            total = c.execute("SELECT COALESCE(SUM(bytes),0) FROM media").fetchone()[0]
            evicted = 0
            if total > max_bytes:
                for r in c.execute("SELECT sha256, bytes FROM media ORDER BY created ASC").fetchall():
                    if total <= max_bytes:
                        break
                    c.execute("UPDATE post_media SET sha256=NULL WHERE sha256=?", (r["sha256"],))
                    c.execute("UPDATE sub_info SET icon_sha=NULL WHERE icon_sha=?", (r["sha256"],))
                    c.execute("UPDATE media_urls SET sha256=NULL, failed_at=?, error='evicted' WHERE sha256=?",
                              (ts, r["sha256"]))
                    total -= r["bytes"]
                    evicted += 1
            counts["evicted_media"] = evicted

            orphans = c.execute(
                "SELECT sha256, path FROM media WHERE sha256 NOT IN "
                "(SELECT sha256 FROM post_media WHERE sha256 IS NOT NULL "
                " UNION SELECT icon_sha FROM sub_info WHERE icon_sha IS NOT NULL)").fetchall()
            for r in orphans:
                doomed_files.append(media_root / r["path"])
                c.execute("DELETE FROM media WHERE sha256=?", (r["sha256"],))
            counts["media_files"] = len(orphans)
            counts["media_urls"] = c.execute(
                "DELETE FROM media_urls WHERE (url NOT IN (SELECT url FROM post_media) "
                " AND url NOT IN (SELECT icon_url FROM sub_info WHERE icon_url IS NOT NULL)) "
                "OR (sha256 IS NOT NULL AND sha256 NOT IN (SELECT sha256 FROM media))").rowcount
            c.execute("DELETE FROM fetch_log WHERE id <= (SELECT MAX(id) FROM fetch_log) - 5000")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        if dry_run:
            c.execute("ROLLBACK")
        else:
            c.execute("COMMIT")
            c.execute("PRAGMA incremental_vacuum")
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    if not dry_run:
        for p in doomed_files:
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        counts["stray_files"] = _sweep_stray(store, media_root)
    counts["dry_run"] = int(dry_run)
    log.info("prune: %s", counts)
    return counts


def _sweep_stray(store: Store, root: Path) -> int:
    """Delete files on disk unknown to the DB (e.g. interrupted downloads)."""
    rows = store.q("SELECT sha256, path FROM media")
    known = {r["path"] for r in rows}
    # Originals of rows rred-compress repointed; it retires them itself after its grace period.
    compressed = {r["sha256"] for r in rows if r["path"].startswith("../")}
    removed = 0
    for dirpath, _, files in os.walk(root):
        for name in files:
            p = Path(dirpath) / name
            rel = str(p.relative_to(root))
            try:
                # Recent files may be a download that is not recorded yet.
                if now() - p.stat().st_mtime < 3600:
                    continue
            except FileNotFoundError:
                continue
            if rel.startswith("tmp" + os.sep) or (rel not in known and name.split(".")[0] not in compressed):
                p.unlink(missing_ok=True)
                removed += 1
    return removed

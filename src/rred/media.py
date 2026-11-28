from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import tempfile
from pathlib import Path

import httpx

from .config import DEFAULT_UA, Settings
from .store import Store, now

log = logging.getLogger(__name__)

EXT = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp",
    "image/avif": ".avif", "video/mp4": ".mp4", "video/webm": ".webm",
}


class MediaTooLarge(Exception):
    pass


def image_size(path: Path) -> tuple[int, int] | None:
    """Width/height from the file header for PNG, GIF, JPEG and WebP."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if head.startswith(b"\x89PNG\r\n\x1a\n"):
                return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            if head[:6] in (b"GIF87a", b"GIF89a"):
                return int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                chunk = head[12:16]
                if chunk == b"VP8X":
                    return int.from_bytes(head[24:27], "little") + 1, int.from_bytes(head[27:30], "little") + 1
                if chunk == b"VP8L":
                    b = int.from_bytes(head[21:25], "little")
                    return (b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1
                if chunk == b"VP8 ":
                    return (int.from_bytes(head[26:28], "little") & 0x3FFF,
                            int.from_bytes(head[28:30], "little") & 0x3FFF)
                return None
            if head[:2] == b"\xff\xd8":
                # Walk JPEG segments until a start-of-frame marker.
                f.seek(2)
                while True:
                    marker = f.read(2)
                    if len(marker) < 2 or marker[0] != 0xFF:
                        return None
                    seg_len = int.from_bytes(f.read(2), "big")
                    if marker[1] in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                        data = f.read(5)
                        return int.from_bytes(data[3:5], "big"), int.from_bytes(data[1:3], "big")
                    f.seek(seg_len - 2, os.SEEK_CUR)
    except OSError:
        return None
    return None


class MediaDownloader:
    """Downloads post media into a content-addressed store: identical files are kept once."""

    def __init__(self, settings: Settings, store: Store):
        self.cfg = settings.media
        # Replaced by the browser's real UA once it has launched (see Service).
        self.ua = settings.fetch.user_agent or DEFAULT_UA
        self.proxy = settings.fetch.proxy
        self.root = settings.media_dir
        self.store = store
        self.transport: httpx.AsyncBaseTransport | None = None  # tests inject a mock transport
        (self.root / "tmp").mkdir(parents=True, exist_ok=True)

    @property
    def kinds(self) -> tuple[str, ...]:
        return ("image", "thumbnail", "video") if self.cfg.download_videos else ("image", "thumbnail")

    def file_path(self, sha: str, ext: str) -> Path:
        return self.root / sha[:2] / f"{sha}{ext}"

    def backfill_dims(self) -> int:
        """Fill width/height for images cached before dimensions were recorded."""
        n = 0
        for r in self.store.media_without_dims():
            dims = image_size(self.root / r["path"]) or (0, 0)
            self.store.set_media_dims(r["sha256"], *dims)
            n += 1
        return n

    async def run_pending(self, limit: int = 200) -> int:
        if self.cfg.mode != "local":
            return 0
        retry_before = now() - int(self.cfg.retry_failed_after_h * 3600)
        # Subreddit icons are cached too; banners are deliberately kept as links only.
        jobs = self.store.pending_media(self.kinds, retry_before, limit) + self.store.pending_icons(retry_before)
        if not jobs:
            return 0
        sem = asyncio.Semaphore(self.cfg.concurrency)
        accept = ("image/webp,image/apng,image/*,*/*;q=0.8" if self.cfg.prefer_webp
                  else "image/jpeg,image/png,image/gif,image/*;q=0.8,*/*;q=0.5")
        headers = {"User-Agent": self.ua, "Referer": "https://www.reddit.com/", "Accept": accept}
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=60, proxy=self.proxy,
                                     transport=self.transport) as client:
            async def one(url: str, fetch_url: str) -> bool:
                async with sem:
                    try:
                        await self._download(client, url, fetch_url)
                        return True
                    except Exception as e:  # noqa: BLE001
                        log.debug("media failed %s: %s", fetch_url, e)
                        self.store.media_failed(url, f"{type(e).__name__}: {e}")
                        return False

            results = await asyncio.gather(*(one(u, f) for u, f in jobs))
        ok = sum(results)
        log.info("media: %d downloaded, %d failed", ok, len(results) - ok)
        return ok

    async def _download(self, client: httpx.AsyncClient, url: str, fetch_url: str | None = None) -> None:
        """Download fetch_url (e.g. a smaller preview copy) and record it as the cached file for url."""
        cap = self.cfg.max_file_mb * 1024 * 1024
        h = hashlib.sha256()
        size = 0
        fd, tmp = tempfile.mkstemp(dir=self.root / "tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                async with client.stream("GET", fetch_url or url) as r:
                    r.raise_for_status()
                    mime = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
                    if int(r.headers.get("content-length") or 0) > cap:
                        raise MediaTooLarge(r.headers["content-length"])
                    async for chunk in r.aiter_bytes(65536):
                        size += len(chunk)
                        if size > cap:
                            raise MediaTooLarge(str(size))
                        h.update(chunk)
                        f.write(chunk)
            if not mime.startswith(("image/", "video/")):
                raise ValueError(f"unexpected content-type {mime!r}")
            sha = h.hexdigest()
            ext = EXT.get(mime, "")
            dest = self.file_path(sha, ext)
            existing = self.store.media_by_sha(sha)
            if existing is not None and (self.root / existing["path"]).exists():
                # Already cached, possibly re-encoded by rred-compress; just link this URL to it.
                os.unlink(tmp)
                self.store.add_media(url, sha, existing["path"], existing["mime"], existing["ext"],
                                     existing["bytes"])
                return
            if dest.exists():
                os.unlink(tmp)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(tmp, dest)
            dims = image_size(dest) if mime.startswith("image/") else None
            self.store.add_media(url, sha, str(dest.relative_to(self.root)), mime, ext, size,
                                 *(dims or (None, None)))
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

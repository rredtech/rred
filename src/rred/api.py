from __future__ import annotations

import asyncio
import hmac
import logging
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__, compat
from .feeds import post_dict, to_json, to_rss
from .fetchers import FetchError, Gated
from .models import SUB_RE, InvalidRequest, Post, SubInfo, parse_subs, search_params, sort_key
from .scheduler import media_loop, prune_loop, scheduler_loop
from .service import NotTracked, RateLimited, SearchDisabled, Service

MEDIA_NAME = re.compile(r"^([0-9a-f]{64})(\.[a-z0-9]{2,5})?$")
FORMATS = ("json", "rss")
KEY_PARAM = re.compile(r"([?&]key=)[^&\s]*")


class RedactKey(logging.Filter):
    """Masks ?key=<token> in uvicorn access log lines."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) >= 3 and isinstance(record.args[2], str):
            args = list(record.args)
            args[2] = KEY_PARAM.sub(r"\1***", args[2])
            record.args = tuple(args)
        return True


class FeedGZip:
    """Gzip JSON/RSS responses but not /media/, whose images are already compressed."""

    def __init__(self, app: ASGIApp, minimum_size: int = 500):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith("/media/"):
            await self.app(scope, receive, send)
        else:
            await self.gzip(scope, receive, send)


@dataclass
class FeedResult:
    subs: list[str]
    key: str
    posts: list[Post]
    meta: dict
    mode: str
    base: str
    info: SubInfo | None = None


def create_app(svc: Service, background: bool = True) -> FastAPI:
    cfg = svc.cfg

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        access = logging.getLogger("uvicorn.access")
        if not any(isinstance(f, RedactKey) for f in access.filters):
            access.addFilter(RedactKey())
        stop = asyncio.Event()
        tasks = []
        if background:
            tasks = [asyncio.create_task(f(svc, stop)) for f in (scheduler_loop, media_loop, prune_loop)]
        yield
        stop.set()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await svc.close()

    app = FastAPI(title="rred", version=__version__, lifespan=lifespan)
    app.add_middleware(FeedGZip)

    def authorized(request: Request) -> bool:
        if not cfg.api_token:
            return True
        header = request.headers.get("authorization", "")
        token = header.removeprefix("Bearer ").strip() if header.startswith("Bearer ") else None
        token = token or request.query_params.get("key") or ""
        # Bytes, because compare_digest rejects non-ASCII str.
        return hmac.compare_digest(token.encode(), cfg.api_token.encode())

    def auth(request: Request) -> None:
        if not authorized(request):
            raise HTTPException(401, "invalid or missing api token")

    async def load(request: Request, sub: str, sort: str, t: str | None, limit: int | None,
                   media: str | None, nsfw: bool | None, after: str | None,
                   default_limit: int, max_limit: int) -> FeedResult:
        try:
            subs = parse_subs(sub)
            key = sort_key(sort, t)
        except InvalidRequest as e:
            raise HTTPException(400, str(e)) from e
        mode = media or cfg.media.mode
        if mode not in ("local", "links"):
            raise HTTPException(400, "media must be local or links")
        limit = max(1, min(limit or default_limit, max_limit))
        after = f"t3_{after}" if after and not after.startswith("t3_") else after
        try:
            posts, meta = await svc.get_feed(subs, key, limit, cfg.include_nsfw if nsfw is None else nsfw, after)
        except NotTracked as e:
            raise HTTPException(404, f"r/{e} is not tracked and on-demand fetching is disabled") from e
        except RateLimited as e:
            raise HTTPException(429, str(e)) from e
        except Gated as e:
            raise HTTPException(404, f"subreddit unavailable (age-gated or nonexistent): {e}") from e
        except FetchError as e:
            raise HTTPException(502, f"fetch failed and nothing cached: {e}") from e
        info = svc.store.get_sub_info(subs[0]) if len(subs) == 1 else None
        return FeedResult(subs, key, posts, meta, mode, cfg.public_base_url or str(request.base_url), info)

    @app.get("/healthz")
    async def healthz(request: Request):
        if not authorized(request):
            return {"ok": True}
        return {"ok": True, "version": __version__, "strategies": svc.chain.status,
                "subs": len(svc.store.list_subs())}

    @app.get("/subs", dependencies=[Depends(auth)])
    async def subs():
        states: dict[str, list] = {}
        for st in svc.store.feed_states():
            states.setdefault(st["sub"], []).append(st)
        return [{**s, "feeds": states.get(s["name"], [])} for s in svc.store.list_subs()]

    @app.get("/stats", dependencies=[Depends(auth)])
    async def stats():
        return svc.store.stats()

    @app.get("/api/search.json", dependencies=[Depends(auth)])
    async def search(request: Request, q: str = "", sub: str | None = None, sort: str = "relevance",
                     t: str | None = None, limit: int | None = Query(None, ge=1), media: str | None = None,
                     nsfw: bool | None = None):
        try:
            query, sort, t = search_params(q, sort, t)
            # A literal + in a query string arrives as a space.
            subs = parse_subs("+".join(sub.split())) if sub else []
        except InvalidRequest as e:
            raise HTTPException(400, str(e)) from e
        mode = media or cfg.media.mode
        if mode not in ("local", "links"):
            raise HTTPException(400, "media must be local or links")
        limit = min(limit or cfg.search.max_posts, cfg.search.max_posts)
        try:
            posts, meta = await svc.search(query, subs, sort, t, limit, cfg.include_nsfw if nsfw is None else nsfw)
        except SearchDisabled as e:
            raise HTTPException(404, "search is disabled") from e
        except RateLimited as e:
            raise HTTPException(429, str(e)) from e
        except Gated as e:
            raise HTTPException(404, f"search unavailable (age-gated): {e}") from e
        except FetchError as e:
            raise HTTPException(502, f"search failed: {e}") from e
        base = cfg.public_base_url or str(request.base_url)
        return JSONResponse({
            "query": query, "subreddit": "+".join(subs) or None, "sort": sort, "t": t,
            "generated": datetime.now(timezone.utc).isoformat(), **meta,
            "count": len(posts), "items": [post_dict(p, mode, base) for p in posts],
        })

    # ---- native rred format: /api/r/{sub}.json|rss ----

    async def native(request: Request, sub: str, sort: str, fmt: str, t: str | None, limit: int | None,
                     media: str | None, nsfw: bool | None, after: str | None):
        if fmt not in FORMATS:
            raise HTTPException(404, "unknown format, use .json or .rss")
        r = await load(request, sub, sort, t, limit, media, nsfw, after,
                       cfg.default_limit, cfg.cache.max_items_per_feed)
        if fmt == "json":
            return JSONResponse(to_json(r.subs, r.key, r.posts, r.mode, r.base, r.meta, r.info))
        body = to_rss(r.subs, r.key, r.posts, r.mode, r.base, str(request.url), r.info)
        return Response(body, media_type="application/rss+xml; charset=utf-8")

    @app.get("/api/r/{sub}.{fmt}", dependencies=[Depends(auth)])
    async def native_feed(request: Request, sub: str, fmt: str, sort: str = "hot", t: str | None = None,
                          limit: int | None = Query(None, ge=1), media: str | None = None,
                          nsfw: bool | None = None, after: str | None = None):
        return await native(request, sub, sort, fmt, t, limit, media, nsfw, after)

    @app.get("/api/r/{sub}/{sort}.{fmt}", dependencies=[Depends(auth)])
    async def native_feed_sorted(request: Request, sub: str, sort: str, fmt: str, t: str | None = None,
                                 limit: int | None = Query(None, ge=1), media: str | None = None,
                                 nsfw: bool | None = None, after: str | None = None):
        return await native(request, sub, sort, fmt, t, limit, media, nsfw, after)

    # ---- Reddit-compatible: same paths and formats as reddit.com, so only the host changes ----

    async def reddit(request: Request, sub: str, sort: str, fmt: str):
        q = request.query_params
        try:
            if fmt not in FORMATS:
                raise HTTPException(404, "Not Found")
            auth(request)
            limit = int(q["limit"]) if q.get("limit", "").isdigit() else None
            nsfw = {"1": True, "0": False}.get(q.get("nsfw", ""))
            r = await load(request, sub, sort, q.get("t"), limit, q.get("media"), nsfw, q.get("after"),
                           default_limit=25, max_limit=100)
        except HTTPException as e:
            if fmt == "json":
                return JSONResponse({"message": e.detail, "error": e.status_code}, e.status_code)
            return Response(str(e.detail), e.status_code, media_type="text/plain")
        if fmt == "json":
            body = compat.listing(r.posts, bool(r.meta["after"]), r.mode, r.base, q.get("raw_json") == "1")
            return JSONResponse(body, media_type="application/json; charset=UTF-8")
        return Response(compat.atom(r.subs, r.key, r.posts, r.mode, r.base, str(request.url), r.info),
                        media_type="application/atom+xml; charset=UTF-8")

    async def reddit_about(request: Request, sub: str):
        q = request.query_params
        try:
            auth(request)
            if not SUB_RE.match(sub):
                raise HTTPException(400, f"invalid subreddit {sub!r}")
            try:
                info = await svc.get_about(sub.lower())
            except (NotTracked, Gated) as e:
                raise HTTPException(404, "Not Found") from e
            except RateLimited as e:
                raise HTTPException(429, str(e)) from e
            except FetchError as e:
                raise HTTPException(502, f"fetch failed and nothing cached: {e}") from e
            if info is None:
                raise HTTPException(404, "Not Found")
        except HTTPException as e:
            return JSONResponse({"message": e.detail, "error": e.status_code}, e.status_code)
        mode = q.get("media") if q.get("media") in ("local", "links") else cfg.media.mode
        body = compat.about(info, mode, cfg.public_base_url or str(request.base_url), q.get("raw_json") == "1")
        return JSONResponse(body, media_type="application/json; charset=UTF-8")

    # Registered before /r/{sub}/{sort}.{fmt}, which would otherwise read "about" as a sort.
    @app.get("/r/{sub}/about.json", include_in_schema=False)
    async def reddit_about_plain(request: Request, sub: str):
        return await reddit_about(request, sub)

    @app.get("/r/{sub}/about/.json", include_in_schema=False)
    async def reddit_about_slash(request: Request, sub: str):
        return await reddit_about(request, sub)

    @app.get("/r/{sub}.{fmt}", include_in_schema=False)
    async def reddit_plain(request: Request, sub: str, fmt: str):
        return await reddit(request, sub, request.query_params.get("sort", "hot"), fmt)

    @app.get("/r/{sub}/.{fmt}", include_in_schema=False)
    async def reddit_slash(request: Request, sub: str, fmt: str):
        return await reddit(request, sub, request.query_params.get("sort", "hot"), fmt)

    @app.get("/r/{sub}/{sort}.{fmt}", include_in_schema=False)
    async def reddit_sorted(request: Request, sub: str, sort: str, fmt: str):
        return await reddit(request, sub, sort, fmt)

    @app.get("/r/{sub}/{sort}/.{fmt}", include_in_schema=False)
    async def reddit_sorted_slash(request: Request, sub: str, sort: str, fmt: str):
        return await reddit(request, sub, sort, fmt)

    # Media is unauthenticated so feed readers can load images; names are unguessable content hashes.
    @app.get("/media/{name}")
    async def media_file(name: str):
        m = MEDIA_NAME.match(name)
        row = svc.store.media_by_sha(m.group(1)) if m else None
        if not row:
            raise HTTPException(404)
        path = cfg.media_dir / row["path"]
        if not path.exists():
            raise HTTPException(404)
        return FileResponse(path, media_type=row["mime"],
                            headers={"Cache-Control": "public, max-age=31536000, immutable"})

    return app

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Annotated

import typer

from .config import Settings, load_settings
from .models import SUB_RE, InvalidRequest, parse_subs, sort_key

app = typer.Typer(help="rred: cached Reddit subreddit feeds (JSON + RSS) without the Reddit API.",
                  no_args_is_help=True, pretty_exceptions_enable=False)
subs_app = typer.Typer(help="Manage scheduled subreddits.", no_args_is_help=True)
app.add_typer(subs_app, name="subs")

_state: dict = {}
ConfigOpt = Annotated[Path | None, typer.Option("--config", "-c", help="Path to config.yaml (env RRED_CONFIG).")]


@app.callback()
def main(config: ConfigOpt = None, verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False):
    settings = load_settings(config)
    level = "DEBUG" if verbose else settings.log_level.upper()
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    _state["settings"] = settings


def _settings() -> Settings:
    return _state["settings"]


def _service(cli: bool = False):
    from .fetchers import FetchChain
    from .service import Service

    s = _settings()
    return Service(s, chain=FetchChain(s, profiles="profiles-cli" if cli else "profiles"))


def _fail(msg: str) -> None:
    typer.secho(msg, fg="red", err=True)
    raise typer.Exit(1)


def _sub(name: str) -> str:
    name = name.lower().removeprefix("r/")
    if not SUB_RE.match(name):
        _fail(f"invalid subreddit name: {name}")
    return name


@app.command()
def serve(host: Annotated[str | None, typer.Option()] = None, port: Annotated[int | None, typer.Option()] = None,
          no_scheduler: Annotated[bool, typer.Option(help="Only serve the API, no background work.")] = False):
    """Run the HTTP API with the scheduler, media downloader and pruner."""
    import uvicorn

    from .api import create_app

    s = _settings()
    uvicorn.run(create_app(_service(), background=not no_scheduler), host=host or s.host, port=port or s.port,
                log_level=s.log_level.lower(), proxy_headers=True, forwarded_allow_ips="*")


@app.command()
def fetch(sub: str, sort: Annotated[list[str] | None, typer.Option("--sort", "-s", help="hot, new, top:week…")] = None,
          limit: Annotated[int | None, typer.Option("--limit", "-n")] = None,
          no_media: Annotated[bool, typer.Option("--no-media", help="Skip media download.")] = False):
    """Fetch a subreddit now and store it in the cache."""
    from .fetchers import FetchError
    from .service import normalize_sorts

    name = _sub(sub)
    try:
        keys = normalize_sorts(sort or ["hot"])
    except InvalidRequest as e:
        _fail(str(e))

    async def run():
        svc = _service(cli=True)
        if limit:
            svc.chain.cfg.max_posts = limit
        code = 0
        try:
            for key in keys:
                try:
                    res = await svc.refresh(name, key, download="none" if no_media else "wait")
                    svc.store.add_on_demand_sub(name, key, svc.cfg.schedule.default_interval_min)
                    typer.echo(json.dumps(res))
                except FetchError as e:
                    typer.secho(f"r/{name} {key}: {e}", fg="red", err=True)
                    code = 1
        finally:
            await svc.close()
        return code

    raise typer.Exit(asyncio.run(run()))


@app.command()
def search(query: str, sub: Annotated[str | None, typer.Option("--sub", help="Limit to subs: a or a+b.")] = None,
           sort: Annotated[str, typer.Option("--sort", "-s", help="relevance, hot, top, new, comments")] = "relevance",
           t: Annotated[str | None, typer.Option(help="hour, day, week, month, year, all")] = None,
           limit: Annotated[int, typer.Option("--limit", "-n")] = 25):
    """Search Reddit posts live and print them as JSON."""
    from .feeds import post_dict
    from .fetchers import FetchError
    from .models import search_params

    try:
        q, sort, t = search_params(query, sort, t)
        subs = parse_subs(sub.lower().removeprefix("r/")) if sub else []
    except InvalidRequest as e:
        _fail(str(e))

    async def run():
        svc = _service(cli=True)
        try:
            posts, _ = await svc.search(q, subs, sort, t, limit, svc.cfg.include_nsfw)
        except FetchError as e:
            typer.secho(f"search: {e}", fg="red", err=True)
            return 1
        finally:
            await svc.close()
        typer.echo(json.dumps([post_dict(p, "links", "") for p in posts], indent=2, ensure_ascii=False))
        return 0

    raise typer.Exit(asyncio.run(run()))


@app.command()
def feed(sub: str, sort: Annotated[str, typer.Option("--sort", "-s")] = "hot",
         t: Annotated[str | None, typer.Option(help="Time range for top/controversial.")] = None,
         fmt: Annotated[str, typer.Option("--format", "-f", help="json or rss")] = "json",
         limit: Annotated[int, typer.Option("--limit", "-n")] = 50,
         media: Annotated[str | None, typer.Option(help="local or links")] = None,
         base_url: Annotated[str | None, typer.Option(help="Base URL for local media links.")] = None,
         reddit: Annotated[bool, typer.Option("--reddit", help="Reddit-compatible format (Atom / Listing JSON).")] = False):
    """Print a feed from the cache (no fetching)."""
    from . import compat
    from .feeds import to_json, to_rss
    from .store import Store

    s = _settings()
    try:
        subs, key = parse_subs(sub.lower().removeprefix("r/")), sort_key(sort, t)
    except InvalidRequest as e:
        _fail(str(e))
    store = Store(s.db_path)
    posts = store.feed(subs, key, limit, s.include_nsfw, s.cache.dedupe_reposts)
    mode = media or s.media.mode
    base = base_url or s.public_base_url or f"http://localhost:{s.port}"
    info = store.get_sub_info(subs[0]) if len(subs) == 1 else None
    if reddit:
        if fmt == "rss":
            sys.stdout.buffer.write(compat.atom(subs, key, posts, mode, base, f"{base}/r/{sub}/.rss", info) + b"\n")
        else:
            typer.echo(json.dumps(compat.listing(posts, False, mode, base, raw_json=True), indent=2,
                                  ensure_ascii=False))
        return
    if fmt == "rss":
        sys.stdout.buffer.write(to_rss(subs, key, posts, mode, base, f"{base}/api/r/{sub}.rss", info) + b"\n")
    else:
        typer.echo(json.dumps(to_json(subs, key, posts, mode, base, {}, info), indent=2, ensure_ascii=False))


@subs_app.command("list")
def subs_list(as_json: Annotated[bool, typer.Option("--json")] = False):
    """List tracked subreddits and their feed status."""
    from .store import Store

    from .service import seed_config_subs

    store = Store(_settings().db_path)
    seed_config_subs(_settings(), store)
    states = {}
    for st in store.feed_states():
        states.setdefault(st["sub"], []).append(st)
    subs = store.list_subs()
    if as_json:
        typer.echo(json.dumps([{**s, "feeds": states.get(s["name"], [])} for s in subs], indent=2))
        return
    if not subs:
        typer.echo("no subreddits tracked")
    for s in subs:
        kind = "config" if s["from_config"] else ("scheduled" if s["scheduled"] else "on-demand")
        typer.echo(f"r/{s['name']:<22} {kind:<10} every {s['interval_min']}m  sorts={','.join(s['sorts'])}")
        for st in states.get(s["name"], []):
            status = "ok" if not st["fail_count"] else f"FAIL x{st['fail_count']}: {st['last_error']}"
            typer.echo(f"    {st['sort']:<14} last_ok={st['last_ok']} via={st['strategy']} {status}")


@subs_app.command("add")
def subs_add(name: str, sorts: Annotated[str | None, typer.Option(help="Comma list, e.g. hot,new,top:week")] = None,
             interval: Annotated[int | None, typer.Option(help="Minutes between fetches.")] = None):
    """Add (or update) a scheduled subreddit."""
    from .service import normalize_sorts
    from .store import Store

    s = _settings()
    name = _sub(name)
    try:
        keys = normalize_sorts(sorts.split(",") if sorts else s.schedule.default_sorts)
    except InvalidRequest as e:
        _fail(str(e))
    store = Store(s.db_path)
    store.upsert_sub(name, keys, interval or s.schedule.default_interval_min, scheduled=True)
    typer.echo(f"tracking r/{name} sorts={','.join(keys)}")


@subs_app.command("remove")
def subs_remove(name: str):
    """Stop tracking a subreddit and drop its cached feed items."""
    from .store import Store

    name = _sub(name)
    if any(c.name.lower() == name for c in _settings().subs):
        typer.secho(f"r/{name} is defined in config.yaml; it will be re-added on next start", fg="yellow", err=True)
    if not Store(_settings().db_path).remove_sub(name):
        _fail(f"r/{name} not tracked")
    typer.echo(f"removed r/{name} (cached posts are deleted on next prune)")


@app.command("prune")
def prune_cmd(dry_run: Annotated[bool, typer.Option("--dry-run")] = False):
    """Delete expired posts, feed items and orphaned media."""
    from .prune import prune
    from .store import Store

    typer.echo(json.dumps(prune(_settings(), Store(_settings().db_path), dry_run=dry_run), indent=2))


@app.command()
def stats():
    """Show cache statistics."""
    from .store import Store

    typer.echo(json.dumps(Store(_settings().db_path).stats(), indent=2))


@app.command()
def check(sub: Annotated[str, typer.Option(help="Subreddit to probe.")] = "pics"):
    """Probe each fetch strategy against Reddit and report what works from this IP."""
    from .fetchers import FetchChain, FetchError

    name = _sub(sub)

    async def run():
        chain = FetchChain(_settings(), profiles="profiles-cli")
        ok_any = False
        try:
            for s in chain.strategies:
                if not s.available():
                    typer.echo(f"{s.name:<8} SKIP  not configured")
                    continue
                try:
                    res = await chain.listing(name, "hot", max_posts=5, only=s.name)
                    ok_any = True
                    typer.secho(f"{s.name:<8} OK    {len(res.posts)} posts in {res.elapsed:.1f}s", fg="green")
                    typer.echo(f"         UA: {chain.user_agent}")
                except FetchError as e:
                    typer.secho(f"{s.name:<8} FAIL  {e}", fg="red")
        finally:
            await chain.close()
        return 0 if ok_any else 1

    raise typer.Exit(asyncio.run(run()))


if __name__ == "__main__":
    app()

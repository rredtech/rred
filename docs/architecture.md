# Architecture

rred is a single Python process (FastAPI under uvicorn) with background tasks, plus an optional sidecar that shares
its data volume.

```mermaid
flowchart LR
    client([Feed reader]) -- HTTP --> api[api.py]
    api --> service[service.py]
    scheduler[scheduler.py] --> service
    service --> store[(store.py<br/>SQLite)]
    service --> chain[fetchers/chain.py]
    chain --> browser[browser]
    chain --> solver[solver]
    chain --> cookies[cookies]
    chain --> parser[parser.py]
    service --> media[media.py]
    media --> files["media/ files<br/>(named by SHA-256)"]
```

## Components

| Module | Role |
|--------|------|
| `cli.py` | Typer command line. `serve` starts everything else |
| `api.py` | HTTP routes, auth, gzip. Native `/api/` and Reddit-compatible `/r/` endpoints |
| `service.py` | Orchestration: fetch a sub, store the result, answer feed requests, on-demand limits |
| `fetchers/` | `chain.py` tries strategies in order with cooldowns. `browser.py` drives a persistent browser profile. `solver.py` calls an external page-rendering service. `cookies.py` loads exported cookies. `base.py` has the shared types and page checks |
| `parser.py` | Turns listing HTML into posts and subreddit info. All selectors live here |
| `store.py` | SQLite schema and queries: posts, feeds, media, tracked subs |
| `media.py` | Downloads images into a content-addressed store and records their size |
| `prune.py` | Retention, per-feed trimming, orphan deletion, size cap, stray-file sweep |
| `scheduler.py` | Background loops: periodic fetches with jitter and backoff, media downloads, pruning |
| `feeds.py`, `compat.py` | Output formats: native RSS and JSON, Reddit-compatible Atom and Listing JSON |
| `models.py`, `config.py` | Data classes, name validation, settings |

## Data layout

Everything is under `data_dir` (`/data` in Docker):

| Path | Contents |
|------|----------|
| `rred.db` | SQLite database |
| `media/<sha[:2]>/<sha><ext>` | Cached images, named by SHA-256 of their content |
| `media/tmp/` | Partial downloads |
| `profiles/<strategy>/` | Persistent browser profiles |

The compression sidecar adds `compress.db`, `media-compressed/` and optionally `media-originals/`.

## Request flow

1. A client requests `/r/homelab/.rss`.
2. `api.py` validates the name and asks `service.py` for the feed.
3. If the cached feed is fresh enough (`on_demand.ttl_min` for untracked subs, the schedule for tracked ones), it is
   served directly. Otherwise `service.py` calls the fetch chain.
4. The chain tries each available strategy in order. A strategy that fails is skipped for
   `fetch.strategy_cooldown_min`.
5. `parser.py` extracts posts. `store.py` upserts them by id, so a post stored under several sorts or subs exists
   once.
6. Media URLs are queued. `media.py` downloads them in the background, and feeds link to `/media/<sha>.<ext>` once a
   file exists, or to the original URL until then.
7. If every strategy fails but cached posts exist, they are served and the sub is reported as `stale`.

## Design notes

- **One writer.** The store uses a single SQLite connection guarded by a lock. The sidecar opens the same database
  separately and only changes the `media.path` of rows it has replaced.
- **Content addressing.** Identical images are stored once. A URL that was already downloaded is never fetched again.
- **Isolation of selectors.** Site markup is parsed only in `parser.py`, and `tests/fixtures/listing.html` mirrors it,
  so a markup change appears as a parser test failure.

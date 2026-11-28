# Configuration

rred reads `config.yaml` (path from `-c` or `RRED_CONFIG`, default `./config.yaml`). The annotated example is
[`config/config.yaml`](../config/config.yaml).

## Environment variables

Every key can be overridden from the environment with the `RRED_` prefix. A double underscore (`__`) marks nesting,
because single underscores are part of key names:

| Variable | Sets |
|----------|------|
| `RRED_PORT=8080` | `port` |
| `RRED_CACHE__RETENTION_DAYS=7` | `cache.retention_days` |
| `RRED_FETCH__SOLVER_URL=http://byparr:8191` | `fetch.solver_url` |

Precedence, highest first: command-line arguments, environment, `config.yaml`, defaults.

## Top level

| Key | Default | Description |
|-----|---------|-------------|
| `data_dir` | `./data` (`/data` in Docker) | SQLite database, media cache and browser profiles |
| `host` | `0.0.0.0` | Listen address |
| `port` | `18765` | Listen port |
| `public_base_url` | request host | Base URL used for `/media` links inside feeds |
| `api_token` | none | When set, feed endpoints require `?key=<token>` or `Authorization: Bearer <token>`. `/media` stays public |
| `log_level` | `INFO` | Python log level |
| `include_nsfw` | `true` | Include NSFW posts in feeds |
| `default_limit` | `50` | Items per feed when `limit` is not given |
| `subs` | `[]` | Subs refreshed on a schedule. A plain name uses the schedule defaults. A mapping may set `sorts` and `interval_min` |

```yaml
subs:
  - homelab
  - name: selfhosted
    sorts: [hot, new, "top:week"]
    interval_min: 60
```

## `schedule`

| Key | Default | Description |
|-----|---------|-------------|
| `default_sorts` | `[hot, new]` | Sorts fetched for a sub that does not list its own |
| `default_interval_min` | `30` | Minutes between refreshes |
| `jitter_s` | `60` | Random delay added to each refresh |
| `max_backoff_min` | `360` | Cap for exponential backoff after failures |
| `prune_interval_min` | `60` | Minutes between prune runs |

## `on_demand`

Subs that are not in `subs` are fetched when first requested.

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `true` | Allow on-demand fetching |
| `ttl_min` | `30` | Refetch an on-demand feed when its cache is older than this |
| `expire_days` | `7` | Drop on-demand subs nobody requested for this long |
| `max_new_per_hour` | `20` | Limit on newly requested subs |

## `search`

Live post search through `GET /api/search.json` and `rred search`.

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `true` | Allow live searches |
| `ttl_min` | `15` | Answer identical searches from memory for this long |
| `max_per_hour` | `60` | Live searches sent to Reddit per hour, across all clients |
| `max_posts` | `25` | Results loaded per search, and the largest `limit`. Higher values scroll longer |

## `cache`

| Key | Default | Description |
|-----|---------|-------------|
| `retention_days` | `14` | Posts not seen in any feed for this long are deleted |
| `max_items_per_feed` | `500` | Each feed is trimmed to this many items |
| `dedupe_reposts` | `true` | Hide later posts whose image hash or link URL already appeared earlier in the same feed |

## `media`

| Key | Default | Description |
|-----|---------|-------------|
| `mode` | `local` | `local` serves cached files from `/media`. `links` uses the original URLs. Override per request with `?media=` |
| `max_width` | `1080` | Download the preview copy up to this width. `0` keeps full-size originals |
| `prefer_webp` | `true` | Ask the CDN for WebP. Set `false` for old feed readers |
| `download_videos` | `false` | Also download video files |
| `max_file_mb` | `50` | Skip files larger than this |
| `max_total_gb` | `5` | Oldest files are evicted past this. Their feeds fall back to original links |
| `concurrency` | `3` | Parallel downloads |
| `retry_failed_after_h` | `24` | Retry a failed download after this long |

Previews at 320, 640 and 1080 px are linked from each listing page. rred takes the largest one no wider than
`max_width`. With `prefer_webp`, those copies are about 80% smaller than the originals with no CPU cost. JSON, RSS
and Atom responses are gzip-compressed for clients that accept it. `/media` files are not re-compressed.

## `fetch`

| Key | Default | Description |
|-----|---------|-------------|
| `strategies` | `[browser, solver, cookies]` | Tried in order. A strategy that fails cools down before it is retried |
| `solver_url` | none | Base URL of an optional external page-rendering service with a FlareSolverr-compatible API |
| `cookies_file` | auto | Cookies file. Default: `cookies.txt` or `cookies.json` next to `config.yaml`, then in `data_dir` |
| `proxy` | none | `http://user:pass@host:port` |
| `channel` | `chrome` | `chrome` uses the installed Google Chrome and falls back to bundled Chromium |
| `headless` | `true` (`false` in Docker) | Docker runs headed under Xvfb |
| `user_agent` | derived | Leave unset to derive it from the installed browser |
| `max_posts` | `50` | Posts to load per fetch |
| `min_delay_s` | `4` | Minimum delay between page loads |
| `page_timeout_s` | `30` | Page load timeout |
| `strategy_cooldown_min` | `10` | How long a failing strategy is skipped |
| `recycle_after` | `200` | Restart the browser after this many page loads |

## Cookies

Export cookies in Netscape `cookies.txt` format or as Cookie-Editor JSON to `config/cookies.txt` or
`config/cookies.json`. The file is reloaded when it changes. Both names are in `.gitignore`. Cookies are secrets:
keep the file out of version control and readable only by the user that runs rred (see the rootless notes in
[Installation](installation.md)).

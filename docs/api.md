# HTTP API

Base URL: `http://<host>:18765`. When `api_token` is set, feed endpoints need `?key=<token>` or
`Authorization: Bearer <token>`. `/healthz` and `/media` are always public, but without the token
`/healthz` returns only `{"ok": true}`. `?key=` is masked in the access log; still prefer the header where
your client supports it, since proxies may log the query string.

## Native API

| Endpoint | Description |
|----------|-------------|
| `GET /api/r/{sub}.json` / `.rss` | Feed (RSS 2.0 with every image in the item). `sub` may be a multi: `homelab+selfhosted` |
| `GET /api/r/{sub}/{sort}.json` / `.rss` | Same, with the sort in the path |
| `GET /media/{sha256}.{ext}` | Cached media file (public, immutable) |
| `GET /subs` | Tracked subs and per-feed fetch status |
| `GET /stats` | Cache statistics |
| `GET /healthz` | Health and the last result of each fetch strategy (details need the token when one is set) |

### Query parameters

| Parameter | Values |
|-----------|--------|
| `after` | Post id to continue from. The JSON response's `after` field gives the next cursor |
| `sort` | `hot`, `new`, `top`, `rising`, `controversial` |
| `t` | `hour`, `day`, `week`, `month`, `year`, `all` (for `top` and `controversial`) |
| `limit` | Number of items (at least 1) |
| `media` | `local` or `links` |
| `nsfw` | `0` or `1` |
| `key` | The API token, when `api_token` is set |

### Stale data

If a fetch fails but older posts are cached, the cached posts are returned and the JSON lists the sub under
`stale`.

### Example

```sh
curl 'localhost:18765/api/r/homelab/top.json?t=week&limit=10'
curl 'localhost:18765/api/r/homelab+selfhosted.rss'
```

## Reddit-compatible endpoints

The `/r/...` paths use the same URLs and formats as reddit.com, so an existing client only needs its host changed:
`https://www.reddit.com/r/homelab/.rss` → `http://<host>:18765/r/homelab/.rss`.

| URL | Response |
|-----|----------|
| `/r/{sub}/.rss`, `/r/{sub}.rss`, `/r/{sub}/{sort}/.rss` | Atom feed with Reddit's layout (thumbnail table, "submitted by", `[link]` `[comments]`, `media:thumbnail`, `t3_` ids) |
| `/r/{sub}/.json`, `/r/{sub}.json`, `/r/{sub}/{sort}/.json` | `{"kind":"Listing","data":{"after","dist","children":[{"kind":"t3","data":{…}}]}}` |
| `/r/{sub}/about.json`, `/r/{sub}/about/.json` | `{"kind":"t5","data":{…}}`: title, description, icon, banner, id, NSFW |

### Behavior

- **Query parameters:** `limit` (default 25, max 100), `after` (`t3_…` or a bare id), `t`, and `raw_json=1`. Without
  `raw_json=1`, `&`, `<` and `>` are HTML-escaped in every string, as Reddit does.
- **Fields:** the `t3` objects carry 111 of the 111 keys real Reddit returned (checked against an archived listing),
  with matching types.
- **Media fields:** `preview`, `thumbnail`, gallery `media_metadata` and `secure_media.reddit_video` point at cached
  `/media/…` files when available.
- **Feed headers** come from the subreddit header on the same listing page, so they cost no extra requests. The
  community icon (2–8 KB) is cached. The banner (45–180 KB) stays a link to the original CDN.
- **Counts:** current pages show no subscriber or online counts, so `subscribers` and `active_user_count` are
  `null`. `about.json` adds `weekly_active_users` and `weekly_contributions` instead.
- **Errors** come back as Reddit-style JSON: `{"message": "…", "error": 404}`.

### Limits

- Only listing pages are supported: no comment pages, user pages or front page.
- Values not visible on a listing page are defaults: awards, `subreddit_subscribers`, `num_crossposts`, `edited`.
- `selftext` is plain text derived from the rendered HTML, not the original markdown.
- Media has one size, so `preview.resolutions` holds only the source image.

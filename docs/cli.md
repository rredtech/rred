# Command line

```
rred [-c CONFIG] [-v] COMMAND [ARGS]
```

| Global option | Description |
|---------------|-------------|
| `-c`, `--config PATH` | Path to `config.yaml`. Overrides `RRED_CONFIG` |
| `-v` | Verbose logging |

In Docker, prefix each command with `docker compose exec rred`.

## Commands

### `serve`

Runs the HTTP API, the scheduler, the media downloader and the pruner.

| Option | Description |
|--------|-------------|
| `--host HOST` | Listen address. Overrides `host` |
| `--port PORT` | Listen port. Overrides `port` |
| `--no-scheduler` | Serve the API only, without background refreshes |

### `fetch SUB`

Fetches a feed now and stores it.

| Option | Description |
|--------|-------------|
| `-s`, `--sort SORT` | Sort to fetch. Repeatable. `top:week` selects the time range |
| `-n`, `--limit N` | Number of posts to load. Defaults to `fetch.max_posts` |
| `--no-media` | Do not download images |

```sh
rred fetch homelab -s hot -s top:week -n 100
```

### `search QUERY`

Searches Reddit posts live and prints them as JSON. Uses the `search` limits and memory cache.

| Option | Description |
|--------|-------------|
| `--sub SUB` | Limit to one sub, or several as `a+b` |
| `-s`, `--sort SORT` | `relevance` (default), `hot`, `top`, `new`, `comments` |
| `--t RANGE` | `hour`, `day`, `week`, `month`, `year`, `all` |
| `-n`, `--limit N` | Number of results (default 25) |

```sh
rred search "docker compose" --sub homelab+selfhosted -s new
```

### `feed SUB`

Prints a feed from the cache without fetching.

| Option | Description |
|--------|-------------|
| `-s`, `--sort SORT` | Sort (default `hot`) |
| `--t RANGE` | Time range for `top` and `controversial` |
| `-f`, `--format json\|rss` | Output format (default `json`) |
| `-n`, `--limit N` | Number of items (default 50) |
| `--media local\|links` | Media mode |
| `--base-url URL` | Base URL for local media links |
| `--reddit` | Reddit-compatible layout (Atom, or Listing JSON) |

### `subs`

| Command | Description |
|---------|-------------|
| `subs list [--json]` | Tracked subs |
| `subs add SUB [--sorts hot,new] [--interval MIN]` | Track a sub on a schedule |
| `subs remove SUB` | Stop tracking a sub |

### `prune`

Deletes expired posts and unreferenced media. `--dry-run` reports what would change.

### `stats`

Prints cache statistics.

### `check`

Reports the result of each fetch strategy. `--sub SUB` chooses the sub to test (default `pics`).

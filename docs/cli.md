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

# Development

## Setup

Requires Python 3.11 or newer.

```sh
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/patchright install chromium
```

Run the server against a local data directory:

```sh
RRED_DATA_DIR=./data .venv/bin/rred -c config/config.yaml serve
```

## Tests

```sh
.venv/bin/pytest
```

Tests use fixtures and stubs, so they need no network and no browser. `tests/conftest.py` provides the fixture
listing and its parsed posts, settings and a store in a temporary directory, a fake fetch chain, and a `stub_media`
helper that replaces media downloads.

| File | Covers |
|------|--------|
| `test_parser.py` | Listing HTML parsing and page classification, against `tests/fixtures/listing.html` |
| `test_feeds.py` | Native RSS and JSON output |
| `test_compat.py` | Reddit-compatible Atom and JSON |
| `test_api.py` | Routes, auth, errors, stale responses |
| `test_store.py` | Schema and queries |
| `test_prune.py` | Retention, trimming, size cap, stray files |
| `test_compression.py` | Preview variant selection, preview downloads, gzip on feeds but not media |
| `test_cookies.py` | Cookie file formats |
| `test_subinfo.py` | Subreddit header parsing and `about.json` |

## Project layout

```
src/rred/        application code (see architecture.md)
tests/           pytest suite and fixtures
config/          example config.yaml
docker/          container entrypoint
docs/            this documentation
```

The compression sidecar is a separate repo: [rred-compress](https://github.com/rredtech/rred-compress).

## Conventions

- Comments are short and only explain code that is hard to follow.
- All site selectors live in `src/rred/parser.py`.
- New settings go in `config.py` with a default, an entry in `config/config.yaml` and a row in
  [configuration.md](configuration.md).

## Adding a setting

1. Add the field and default to the matching model in `config.py`.
2. Use it through `Settings`, never by reading the environment directly.
3. Document it in `config/config.yaml` and `docs/configuration.md`.
4. Environment override works automatically: `RRED_<SECTION>__<KEY>`.

## Updating the parser

When markup changes, save a fresh listing as a fixture, update the selectors in `parser.py`, and let the failing
tests in `test_parser.py` and `test_subinfo.py` guide the change.

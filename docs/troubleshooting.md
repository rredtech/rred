# Troubleshooting

Start with `rred check` and `GET /healthz`. Both report the last result of each fetch strategy. Add `-v` to any
command for debug logs.

| Symptom | Check |
|---------|-------|
| Fetches fail | Run `rred check`. Read the container log: `docker compose logs rred` |
| Feed is empty or `stale` | The last fetch failed and older posts, if any, were served. Check `/subs` for the per-feed status |
| Parser returns no posts after a markup change | Update the selectors in `src/rred/parser.py`. The parser tests show what broke |
| Media links point to the original URLs | The file is not downloaded yet, was evicted by `media.max_total_gb`, or `media.mode` is `links` |
| `permission denied` on `/data` under Podman | The user mapping changed after the first start. Recreate the volume or `chown` it to uid 1000 |
| `permission denied` on `/config` under rootless Docker | Make `config/` and the files in it world-readable. See [Installation](installation.md#rootless-docker) |
| Containers do not start after a reboot (rootless) | `loginctl enable-linger $USER`. With Podman, also enable `podman-restart.service` |
| Healthcheck missing under Podman | Podman drops `HEALTHCHECK` from OCI images. Poll `/healthz` from your monitor |
| Cache grows too large | Lower `media.max_total_gb` or `cache.retention_days`, then run `rred prune` |
| Compression sidecar will not build from the compose file | The build pulls `rredtech/rred-compress` from GitHub. Check network and repository access |

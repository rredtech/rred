# Installation

## Docker

Requires Docker with Compose, or Podman.

```sh
$EDITOR config/config.yaml
docker compose up -d --build
docker compose exec rred rred check
curl localhost:18765/healthz
```

| Option | How |
|--------|-----|
| Host port (default 18765) | Edit `ports` and `RRED_PUBLIC_BASE_URL` in `docker-compose.yml` |
| arm64 | Google Chrome has no arm64 build. Set `BROWSER: chromium` in `docker-compose.yml` |
| Image compression | `docker compose -f docker-compose.yml -f docker-compose.compress.yml up -d --build`. See [rred-compress](https://github.com/rredtech/rred-compress) |
| Optional page-rendering service | `docker compose --profile solver up -d`, then set `RRED_FETCH__SOLVER_URL` |

The container runs as uid 1000. State lives in the `rred-data` volume mounted at `/data`. Configuration is mounted
read-only from `./config` at `/config`.

## Rootless Docker and Podman

No root is needed inside or outside the container: rred runs as uid 1000 and listens on an unprivileged port. Run
every command as your normal user, without `sudo`.

### Podman

The Podman-only lines are commented out in the compose files. Before the first start:

1. In `docker-compose.yml`, uncomment `x-podman` and `userns_mode: "keep-id:uid=1000,gid=1000"`.
2. In `docker-compose.compress.yml`, uncomment `userns_mode` if you use the sidecar.
3. On SELinux hosts, switch the `./config` mount to the `:ro,z` form shown in the file.
4. Use `podman compose` in place of `docker compose` (Podman 4.3 or newer).

If you change the mapping after the first start, files already in `rred-data` keep their old owner and rred can no
longer write to them. Recreate the volume or `chown` its contents.

### Rootless Docker

Leave the Podman lines commented out. Your host user appears as root in the container, so uid 1000 reads `./config`
through the "others" permissions: `config.yaml` and any cookies file must be world-readable (`chmod 644`, and `755`
on `config/`). Cookies are login secrets, so on a shared machine also `chmod 700` the project directory.

### Both

- Run `loginctl enable-linger $USER` to keep containers running after logout and start them at boot.
- Podman also needs `systemctl --user enable podman-restart.service`. Some versions restart only
  `restart: always` containers there, so change `unless-stopped` if rred does not come back after a reboot.
- The compression sidecar sets CPU and memory limits. Rootless engines need cgroup v2 with the `cpu` and `memory`
  controllers delegated to your user. Otherwise remove `cpus` and `mem_limit` from `docker-compose.compress.yml`.
- Podman's default OCI image format drops the image's `HEALTHCHECK`. Poll `/healthz` from your monitor instead.

## From source

Requires Python 3.11 or newer.

```sh
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/patchright install chromium
RRED_DATA_DIR=./data .venv/bin/rred -c config/config.yaml serve
```

The default is a headless browser. To run headed, as the Docker image does, start a virtual display first
(`Xvfb :99 &`, `export DISPLAY=:99`) and set `RRED_FETCH__HEADLESS=false`.

## Upgrading

```sh
git pull
docker compose up -d --build
```

The SQLite database and media cache stay in the `rred-data` volume across rebuilds.

## Backups

Everything worth keeping is in the data volume. Stop writes by stopping the container, then archive it:

```sh
docker compose stop rred
docker run --rm -v rred_rred-data:/data:ro -v "$PWD":/backup alpine \
  tar czf /backup/rred-data.tar.gz -C /data .
docker compose start rred
```

The volume name is `<project>_rred-data`, where the project is the directory name (`rred` by default). The cache
can also be rebuilt from scratch: deleting the volume loses stored posts and media, not configuration.

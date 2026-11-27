FROM python:3.15-slim-trixie

# "chrome" = Google Chrome stable (amd64 only); "chromium" for arm64.
ARG BROWSER=chrome

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    LANG=en_US.UTF-8 \
    TZ=UTC \
    DISPLAY=:99 \
    RRED_CONFIG=/config/config.yaml \
    RRED_DATA_DIR=/data \
    RRED_FETCH__HEADLESS=false \
    RRED_FETCH__CHANNEL=${BROWSER}

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      xvfb xauth tini locales ca-certificates fonts-liberation fonts-noto-color-emoji \
 && sed -i 's/^# *en_US.UTF-8/en_US.UTF-8/' /etc/locale.gen && locale-gen \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install . \
 && patchright install --with-deps ${BROWSER} \
 && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 rred \
 && mkdir -p /data /config \
 && chown rred:rred /data
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/entrypoint.sh

USER rred
VOLUME /data
EXPOSE 18765
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18765/healthz', timeout=5)"

ENTRYPOINT ["tini", "--", "entrypoint.sh"]
CMD ["serve"]

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080 \
    TAILSCALE_STATE_DIR=/tmp/tailscale

# ffmpeg for cutting/merging/keyframes, unzip for the Deno release archive,
# tailscale binaries copied from the official image (userspace networking, no TUN needed).
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl ffmpeg unzip \
    && rm -rf /var/lib/apt/lists/*

# Deno: yt-dlp's recommended JavaScript runtime for YouTube player challenges (official release binary).
RUN curl -fsSL -o /tmp/deno.zip https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip \
    && unzip -q /tmp/deno.zip -d /usr/local/bin \
    && rm /tmp/deno.zip \
    && chmod 755 /usr/local/bin/deno \
    && deno --version

COPY --from=tailscale/tailscale:stable /usr/local/bin/tailscaled /usr/local/bin/tailscale /usr/local/bin/

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY entrypoint.sh .
RUN chmod +x entrypoint.sh \
    && useradd --create-home --uid 10001 worker \
    && mkdir -p /tmp/tailscale \
    && chown -R worker:worker /srv /tmp/tailscale

USER worker
EXPOSE 8080

ENTRYPOINT ["./entrypoint.sh"]

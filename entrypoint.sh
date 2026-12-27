#!/bin/sh
# Starts tailscaled in userspace mode (SOCKS5 + HTTP proxy on localhost:1055),
# joins the tailnet and routes outbound traffic through the home exit node,
# then starts the FastAPI worker. Without TAILSCALE_AUTHKEY it starts in direct mode
# (local development only).
set -eu

PROXY_ADDR="${TAILSCALE_PROXY_ADDR:-localhost:1055}"
STATE_DIR="${TAILSCALE_STATE_DIR:-/tmp/tailscale}"
SOCK="${STATE_DIR}/tailscaled.sock"

if [ -n "${TAILSCALE_AUTHKEY:-}" ]; then
  mkdir -p "$STATE_DIR"
  echo "[entrypoint] starting tailscaled (userspace networking, proxy $PROXY_ADDR)"
  tailscaled \
    --tun=userspace-networking \
    --socks5-server="$PROXY_ADDR" \
    --outbound-http-proxy-listen="$PROXY_ADDR" \
    --statedir="$STATE_DIR" \
    --socket="$SOCK" \
    --port=0 >/tmp/tailscaled.log 2>&1 &

  # Wait for the local daemon socket.
  i=0
  until [ -S "$SOCK" ] || [ "$i" -ge 30 ]; do i=$((i + 1)); sleep 1; done

  set -- --auth-key="${TAILSCALE_AUTHKEY}" \
         --hostname="${TAILSCALE_HOSTNAME:-rota-clip-worker}" \
         --accept-dns=false \
         --timeout=60s
  if [ -n "${TAILSCALE_EXIT_NODE:-}" ]; then
    set -- "$@" --exit-node="${TAILSCALE_EXIT_NODE}" --exit-node-allow-lan-access=false
  fi
  # Ephemeral nodes are removed automatically when the container stops.
  # Ephemeral behaviour comes from the auth key itself (created as "Ephemeral" in the admin console).
  echo "[entrypoint] tailscale up (exit node: ${TAILSCALE_EXIT_NODE:-none})"
  tailscale --socket="$SOCK" up "$@"

  # Verify the SOCKS5 proxy answers before serving traffic.
  i=0
  until curl -fsS -m 10 --socks5-hostname "$PROXY_ADDR" https://www.google.com/generate_204 >/dev/null 2>&1; do
    i=$((i + 1))
    if [ "$i" -ge 12 ]; then
      echo "[entrypoint] WARNING: proxy $PROXY_ADDR not ready after $i tries; /proxy-check will report it"
      break
    fi
    sleep 2
  done
  export YT_PROXY_URL="socks5://${PROXY_ADDR}"
  export TAILSCALE_ENABLED=1
else
  echo "[entrypoint] TAILSCALE_AUTHKEY not set; running without Tailscale (direct egress)"
  export TAILSCALE_ENABLED=0
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8080}" --proxy-headers

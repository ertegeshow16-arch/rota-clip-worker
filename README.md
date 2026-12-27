# Rota Video Plugin

Universal, standalone video plugin that lets **any Claude or ChatGPT agent** watch, transcribe, clip and
download public videos. One container exposes two surfaces:

- **MCP server** (Streamable HTTP, JSON-RPC 2.0) at `POST /mcp` for Claude Desktop, Claude Code and claude.ai custom connectors.
- **REST API + OpenAPI schema** at `/openapi.json` for ChatGPT Custom GPT Actions / Connectors.

Runs scale-to-zero on Google Cloud Run (min instances 0, so no fixed cost) and reaches YouTube through a
pluggable egress layer: a Tailscale exit node on any internet-connected device you own, your own
(BYO) proxy, or direct egress.

Only public YouTube URLs are accepted. Use it for content you own or are allowed to access, and respect
copyright and YouTube's Terms of Service.

## Endpoints

| Method | Path | operationId | Purpose |
| --- | --- | --- | --- |
| GET | `/health` | `health` | Liveness, active egress mode, JS runtime, configured storage |
| GET / POST | `/proxy-check` | `checkProxy` / `checkProxyWithOptions` | Active proxy mode, direct IP, proxy IP, exit node status |
| POST | `/watch` | `watchVideo` | Metadata + timestamped transcript + sampled keyframes (base64 JPEG or uploaded) |
| POST | `/transcript` | `getTranscript` | Transcript/subtitles with timestamped segments |
| POST | `/clip` | `downloadClip` | MP4 clip between `start` and `end` seconds |
| POST | `/audio` | `downloadAudio` | Audio track (m4a/mp3/opus), optional time range |
| GET | `/jobs/{job_id}` | `getJob` | Job record |
| POST | `/mcp` | – | MCP Streamable HTTP endpoint |
| GET | `/openapi.json`, `/docs` | – | OpenAPI schema and Swagger UI |

All endpoints except `/health`, `/openapi.json` and `/docs` require `Authorization: Bearer <API_BEARER_TOKEN>`.

### `/watch` example

```bash
curl -X POST "$URL/watch" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"url": "https://www.youtube.com/watch?v=VIDEO_ID", "start": 30, "end": 90, "max_frames": 6, "lang": "en"}'
```

Returns `metadata` (title, channel, duration, upload date), `transcript` (timestamped segments + text) and
`keyframes` (640px-wide JPEGs as `data:image/jpeg;base64,...`, or storage links with `"frame_delivery": "storage"`).

Common optional fields on media requests: `destination` (`none`, `gcs`, `gdrive`, `r2`, `auto`),
`folder_name`, `proxy_mode` (`auto`, `tailscale`, `byo`, `direct`).

## MCP tools

| Tool | Maps to |
| --- | --- |
| `watch_video` | `/watch`; keyframes are returned as MCP `image` content blocks |
| `get_transcript` | `/transcript` |
| `download_clip` | `/clip` |
| `download_audio` | `/audio` |
| `check_proxy` | `/proxy-check` |
| `get_job` | `/jobs/{job_id}` |

Supported methods: `initialize`, `ping`, `tools/list`, `tools/call`, notifications (HTTP 202). The server is stateless.

### Connect to Claude

- **Claude Code:**
  ```bash
  claude mcp add --transport http rota "$URL/mcp" --header "Authorization: Bearer $TOKEN"
  ```
- **Claude Desktop:** remote MCP servers that need a custom header can be bridged with `mcp-remote`:
  ```json
  {
    "mcpServers": {
      "rota": {
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://YOUR-SERVICE/mcp", "--header", "Authorization: Bearer YOUR_TOKEN"]
      }
    }
  }
  ```
- **claude.ai custom connector:** add `https://YOUR-SERVICE/mcp` as a custom connector.

### Connect to ChatGPT

1. Create a Custom GPT → **Configure** → **Actions** → **Import from URL**: `https://YOUR-SERVICE/openapi.json`.
2. Authentication: **API Key**, Auth Type **Bearer**, key = your API token.
3. Save. The actions `watchVideo`, `getTranscript`, `downloadClip`, `downloadAudio`, `checkProxy`, `getJob` appear.

> Note: if the Cloud Run service is deployed with `--no-allow-unauthenticated`, Google IAM rejects requests
> before they reach the app, and Claude/ChatGPT cannot attach a Google identity token. For connector use, the
> service must allow unauthenticated Cloud Run invocations; the app's own bearer token still protects every
> data endpoint. Alternatively put an authenticating gateway in front.

## Egress proxy modes

| Mode | How it works |
| --- | --- |
| `tailscale` | Userspace Tailscale (`tailscaled --tun=userspace-networking`) exposes SOCKS5 on `127.0.0.1:1055`; traffic exits through your exit node (home PC, Raspberry Pi, mini PC, phone on the tailnet). |
| `byo` | Bring your own HTTP/HTTPS/SOCKS5 proxy from `BYO_PROXY_URL` (Secret Manager in Cloud Run). Credentials are never logged or returned; `/proxy-check` shows `scheme://***@host:port`. |
| `direct` | Direct egress. Optional `PO_TOKEN` / `YTDLP_EXTRACTOR_ARGS` for testing. |
| `auto` (default) | Tailscale if its SOCKS5 port is open, else BYO if configured, else direct. |

Per-request `proxy_url` is accepted only when `ALLOW_REQUEST_PROXY_URL=1`.

Cloud provider VPC IPs (GCP, AWS, Azure, Oracle) are datacenter ranges and are recognised as such by YouTube;
a residential/mobile exit (your own device via Tailscale, or a BYO residential/mobile proxy) is what avoids
datacenter bot checks.

## Storage destinations

`none` (inline response), `gcs` (V4 signed URL + `gs://` URI, bucket `GCS_BUCKET`), `gdrive`
(folder `folder_name` or `DEFAULT_DRIVE_FOLDER`, default `Rota_Clips`; share it with the runtime service account),
`r2` (Cloudflare R2 via `R2_ACCOUNT_ID`/`R2_ENDPOINT`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`; presigned URL),
`auto` (first of gdrive, gcs, r2 that succeeds).

## JavaScript runtime

The image installs the official **Deno** binary, which yt-dlp uses to solve YouTube player challenges, so the
`No supported JavaScript runtime could be found` warning does not appear.

## Local run

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export API_BEARER_TOKEN=dev-token JOB_STORE=sqlite
uvicorn app.main:app --port 8080
curl localhost:8080/health
curl -H "Authorization: Bearer dev-token" localhost:8080/proxy-check
curl -H "Authorization: Bearer dev-token" -H "Content-Type: application/json" \
  -X POST localhost:8080/mcp -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

## Exit node (one-time)

1. On any internet-connected device: install Tailscale and advertise it as an exit node
   (`sudo tailscale set --advertise-exit-node` on Linux), then approve it in the admin console.
2. Create an **ephemeral, pre-approved** auth key and store it in Secret Manager as `tailscale-authkey`.
3. Set `TAILSCALE_EXIT_NODE` to that device's name or 100.x IP.

## Deploy

`deploy/deploy_cloudrun.sh` deploys with `--min-instances 0 --max-instances 2 --cpu 1 --memory 1Gi`,
`--no-allow-unauthenticated`, and wires `API_BEARER_TOKEN` (and optional `TAILSCALE_AUTHKEY`, `BYO_PROXY_URL`) from Secret Manager.

## License

MIT (planned).

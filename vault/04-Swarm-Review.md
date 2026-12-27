---
title: Rota Swarm Review
date: 2026-12-27
tags:
  - review
  - swarm
  - rota-clip-worker
swarm_members:
  - name: architect
    role: ecc-architect
    source_repo: affaan-m/ECC
  - name: security
    role: ecc-security-reviewer
    source_repo: affaan-m/ECC
  - name: simplicity
    role: karpathy-simplicity-reviewer, ponytail-simplicity-reviewer
    source_repo: multica-ai/andrej-karpathy-skills, DietrichGebert/ponytail
  - name: dx
    role: impeccable-finish-reviewer
    source_repo: pbakaus/impeccable
  - name: scribe
    role: obsidian-vault-scribe
    source_repo: obsidianmd/obsidian-skills
---

# Rota Swarm Review (2026-12-27)

Consolidated, directly verified multi-agent review of `rota-clip-worker`. Back to [[00-Index]]; see [[01-Architecture]], [[02-Budget-and-GCP]], and [[03-Decisions]].

> [!summary] Verification Summary
> - **24 raw findings** across 4 read-only reviewers (#6–#9) → **17 verified, deduplicated findings** (**10 High**, **6 Medium**, **1 Low**).
> - Every `file:line` reference was re-checked directly against the current workspace; off-by-one line numbers and a Firestore op count (7 ops/job vs 5) were corrected during consolidation.
> - Baseline security checks passed: no hardcoded secrets in `app/*.py`, parameterized SQLite queries in `app/db.py`, and `hmac.compare_digest` with fail-closed `API_BEARER_TOKEN` in `app/main.py:67-75`.

## Swarm Members

| Worker | Custom Agent Role File | Source Repo | Scope |
| --- | --- | --- | --- |
| `architect` | `.agents/agents/ecc-architect/agent.md` | `affaan-m/ECC` | Read-only architecture review (`README.md`, `vault/01-Architecture.md`, `app/*.py`) |
| `security` | `.agents/agents/ecc-security-reviewer/agent.md` | `affaan-m/ECC` | Read-only security review (`app/*.py`, config & headers) |
| `simplicity` | `.agents/agents/karpathy-simplicity-reviewer/agent.md`, `.agents/agents/ponytail-simplicity-reviewer/agent.md` | `multica-ai/andrej-karpathy-skills`, `DietrichGebert/ponytail` | Read-only simplicity & YAGNI review (`app/*.py` & repo) |
| `dx` | `.agents/agents/impeccable-finish-reviewer/agent.md` | `pbakaus/impeccable` | Read-only DX, docs, MCP & OpenAPI review (`README.md`, `vault/`, `app/*.py`) |
| `scribe` | `.agents/agents/obsidian-vault-scribe/agent.md` | `obsidianmd/obsidian-skills` | Verify, deduplicate, rank findings & record in `vault/` |

## Ranked Findings

### High

1. **Blocking asyncio event loop & unbounded JSON-RPC batching on `/mcp`** *(architect, security)*
   - **Locations:** `app/main.py:151-152`, `app/main.py:362-386`, `app/main.py:746-778`, `app/main.py:785-813`, `app/main.py:816-828`
   - **Issue:** `async def mcp_post` executes blocking `subprocess.run` (`yt-dlp`, `ffmpeg`, `curl`) and sync DB/HTTP calls directly on uvicorn's event loop, including across unbounded JSON-RPC batch arrays (`:822-824`). Any active MCP media call freezes `/health` (triggering Cloud Run restarts) and `/jobs/{job_id}`. `/mcp` also lacks MCP Streamable HTTP `Origin` validation (DNS rebinding).
   - **Fix:** Offload `_handle_rpc` with `anyio.to_thread.run_sync` (or use a sync route), cap/reject multi-tool batch arrays, and validate `Origin` on `/mcp`.

2. **SSRF via unvalidated `proxy_url` & DNS leaks on `socks4` / uppercase `SOCKS5://`** *(security, architect, simplicity)*
   - **Locations:** `app/proxy.py:27`, `app/proxy.py:104-108`, `app/proxy.py:126-130`, `app/proxy.py:165-167`, `app/main.py:584-590`
   - **Issue:** When `ALLOW_REQUEST_PROXY_URL=1`, `validate_proxy_url()` only validates scheme and non-empty hostname—no DNS/IP filter blocks loopback (`127.0.0.0/8`, `::1`), RFC1918, Tailnet CGNAT (`100.64.0.0/10`), or GCP metadata (`169.254.169.254`). `PROXY_SCHEMES` allows `socks4` (local DNS), and case-sensitive `startswith("socks5://")` is duplicated in `app/proxy.py:165-166` and `app/main.py:586-587` (`SOCKS5://` leaks local DNS).
   - **Fix:** Drop `socks4`; resolve hostnames and reject loopback, link-local, RFC1918, CGNAT, private IPv6, and `*.internal` (or enforce an allowlist); centralize case-insensitive `socks5://` → `socks5h://` normalization in one helper.

3. **`REQUIRE_PROXY=1` egress policy bypass via per-request `proxy_mode: "direct"`** *(security, architect)*
   - **Locations:** `app/proxy.py:116-157` (`app/proxy.py:139-140`, `app/proxy.py:157`)
   - **Issue:** `_require_proxy()` is enforced only inside `if chosen == "auto":`. Any authenticated caller sending `"proxy_mode": "direct"` falls through to `return ProxyChoice("direct", None, source)` at `:157`, bypassing `REQUIRE_PROXY=1` and `PROXY_MODE=tailscale|byo`.
   - **Fix:** Reject `chosen == "direct"` whenever `_require_proxy()` is true, and optionally disable per-request `proxy_mode` overrides when policy-locked.

4. **Secret env inheritance, argv credential exposure & unpinned runtime JS execution** *(security)*
   - **Locations:** `app/main.py:151-152`, `app/main.py:219-220`, `app/proxy.py:167`, `app/main.py:588`, `entrypoint.sh:27`, `entrypoint.sh:56`, `Dockerfile:16`
   - **Issue:** `_run()` spawns `yt-dlp`/`deno`/`ffmpeg`/`curl` with the full inherited environment (`API_BEARER_TOKEN`, `BYO_PROXY_URL`, `R2_SECRET_ACCESS_KEY`, `PO_TOKEN`, plus `TAILSCALE_AUTHKEY` which `entrypoint.sh:56` never unsets). `_ytdlp_base()` defaults to `--remote-components ejs:github` (executing floating remote JS in Deno), `Dockerfile:16` downloads unpinned Deno `latest` without checksum verification, and `entrypoint.sh:27` / `app/proxy.py:167` / `app/main.py:588` pass secrets via argv.
   - **Fix:** Pass a minimal `env` allowlist (`PATH`, `HOME`, `TMPDIR`, `LANG`) in `_run()`; `unset TAILSCALE_AUTHKEY` in `entrypoint.sh` before `exec uvicorn`; pin Deno with SHA-256 verification and pin/disable `YTDLP_REMOTE_COMPONENTS`.

5. **Loose YouTube URL, extractor, output-template & subtitle-regex validation** *(security)*
   - **Locations:** `app/main.py:79-83`, `app/main.py:128`, `app/main.py:138`, `app/main.py:214-221`, `app/main.py:327-329`, `app/main.py:396-398`, `app/main.py:429-431`
   - **Issue:** `_check_youtube()` permits cleartext `http://` and arbitrary paths/ports (e.g. `/redirect?...`), while `_ytdlp_base()` omits `--ies youtube`, `--proto https`, and `--` before `url`. Raw `info.get("id")` (`vid`) is interpolated directly into `-o` templates (`:398`, `:431`) without `_safe_name(vid)`. `languages`/`lang` (`:128`, `:138`) are interpolated unvalidated into `--sub-langs` regexes (`:327-329`).
   - **Fix:** Require `https://` with strict YouTube video URL/ID validation (no userinfo/ports); pass `--ies youtube` and `--` before `url`; sanitize `vid` via `_safe_name()`; validate language codes against a bounded BCP-47 regex.

6. **Container OOM risk on 1 GiB Cloud Run (`/tmp` tmpfs + buffered R2 uploads)** *(architect, simplicity)*
   - **Locations:** `app/main.py:370`, `app/main.py:408-418`, `app/storage.py:171`, `deploy/deploy_cloudrun.sh:50`, `README.md:137`
   - **Issue:** Cloud Run mounts `/tmp` on in-memory `tmpfs` counted against `--memory 1Gi`. `_clip` keeps both raw downloaded media and the `ffmpeg` output in `/tmp` simultaneously (`:408-418`), and `upload_r2` loads full files into RAM via `path.read_bytes()` (`app/storage.py:171`) alongside `tailscaled`, uvicorn, and `ffmpeg`.
   - **Fix:** Delete intermediate media immediately after transcode/remux, stream R2 uploads from disk (or drop unwired R2 — see #13), and either raise memory to `>=2Gi` or reduce default clip limits.

7. **Multiplicative `yt-dlp` spawning in `_keyframes`, no shared deadline & Cloud Run timeout mismatch** *(architect, dx)*
   - **Locations:** `app/main.py:40`, `app/main.py:156-201`, `app/main.py:476-503`, `.env.example:55`, `deploy/deploy_cloudrun.sh:53`
   - **Issue:** `_keyframes` (`:483-490`) spawns a new `yt-dlp` + Deno pipeline per keyframe (up to 12) and `_run_ytdlp` (`:179-201`) restarts its 3-client cascade (`default,mweb,web_embedded`) on every frame (up to 36+ invocations, each `timeout=180` at `:490` with no shared deadline). Additionally, `JOB_TIMEOUT_SECONDS=1500` (`app/main.py:40`, `.env.example:55`) exceeds Cloud Run's `--timeout 900` (`deploy/deploy_cloudrun.sh:53`), leaving timed-out jobs stranded in `"running"`.
   - **Fix:** Reuse the stream URL and working `player_client` from `_probe_info` (or fetch one `<=480p` stream once and seek with `ffmpeg -ss`), enforce a single shared job deadline, and set `JOB_TIMEOUT_SECONDS <= 840`.

8. **Job persistence fragility: Firestore 1 MiB cap, stuck `"running"` jobs, 7 ops/job & silent upload failures** *(architect, simplicity)*
   - **Locations:** `app/main.py:362-386`, `app/main.py:531-532`, `app/main.py:542-545`, `app/main.py:778`, `app/db.py:35`, `app/db.py:90-95`, `app/db.py:110-120`, `app/storage.py:217-218`, `deploy/deploy_cloudrun.sh:49`
   - **Issue:** `_execute` persists full `result` (up to 12 base64 JPEGs + 200 KB text + 5,000 segments) into one Firestore document, risking Firestore's 1 MiB limit. On `HTTPException` (`app/main.py:376-377`), `_execute` re-raises without updating the job record, stranding it in `"running"`. `store_file` (`app/storage.py:217-218`) returns `storage="not-uploaded"` instead of raising, so jobs are marked `"done"` (and MCP `isError=False` at `:778`) even though `finally` deletes the temp file (`:384`). `FirestoreStore.update` (`app/db.py:90-95`) performs 2 reads + 1 write per call, totaling 7 Firestore ops per sync job (`create` + 2 `update` calls), and silent fallback to `/tmp/rota_jobs.sqlite3` (`app/db.py:35,119`) breaks `GET /jobs/{job_id}` across `max-instances 2`.
   - **Fix:** Strip inline `data_uri` blobs before DB writes; mark jobs `"error"` before re-raising `HTTPException`; raise on upload failure when `destination != "none"`; replace `update()`'s double-read with direct `put`/`set` at start and finish (2 ops/job); fail fast when `JOB_STORE=firestore` in multi-instance Cloud Run.

9. **OpenAPI auth & schema defects break ChatGPT Custom GPT Actions and Swagger UI** *(dx, security)*
   - **Locations:** `app/main.py:67`, `app/main.py:609-666`, `app/main.py:842-855`, `README.md:30`, `README.md:77-81`
   - **Issue:** `require_token` (`:67`) uses raw `Header(...)` instead of `HTTPBearer`, duplicating an `authorization` header param alongside `bearerAuth` (`:847-849`). Global `schema["security"] = [{"bearerAuth": []}]` (`:850`) marks public `GET /health` (`:609`) as authenticated contrary to `README.md:30`. Routes return untyped `dict[str, Any]` (`:610-666`), producing empty `{}` response schemas. `schema["servers"]` (`:851-853`) is omitted unless `PUBLIC_BASE_URL` is set (undocumented in `README.md` and unset in `deploy/deploy_cloudrun.sh`), breaking ChatGPT "Import from URL". Unauthenticated `/openapi.json` (`:849`) also discloses the Secret Manager name `rota-api-token`.
   - **Fix:** Switch `require_token` to `HTTPBearer(auto_error=False)`, remove global `schema["security"]`, add Pydantic `response_model` definitions, document/populate `PUBLIC_BASE_URL`, and strip Secret Manager names from OpenAPI metadata.

10. **REST error contract & `/watch` response shape mismatch in `README.md`** *(dx)*
    - **Locations:** `README.md:32-40`, `app/main.py:362-386`
    - **Issue:** `README.md:39-40` implies `POST /watch` returns top-level `metadata`, `transcript`, and `keyframes`, whereas `_execute()` wraps all media responses in a job envelope `{id, kind, status, request, result, created_at, updated_at}`. Failed or timed-out jobs (`:378-382`) return HTTP 200 OK with `status: "error"`, unlike proxy/lock rejections (HTTP 400/429/503).
    - **Fix:** Show an actual job-envelope JSON example in `README.md`, and return 4xx/5xx on failed jobs (with `job_id`) or explicitly document the HTTP 200 `status: "error"` contract.

### Medium

11. **Silent `frame_delivery: "storage"` fallback trap in `WatchRequest`** *(dx)*
    - **Locations:** `README.md:40`, `app/main.py:133-142`, `app/main.py:539-545`
    - **Issue:** `WatchRequest.destination` defaults to `"none"` (`:142`) and `_watch()` requires `storage.normalize(req.destination) != "none"` (`:539`), so sending `"frame_delivery": "storage"` alone (per `README.md:40`) silently skips upload and returns inline base64 JPEGs with no warning.
    - **Fix:** Auto-promote `destination` from `"none"` to `"auto"` when `frame_delivery == "storage"` (or return HTTP 422), and show both fields in `README.md:40`.

12. **MCP schema drift, protocol-version mismatch & incomplete `claude.ai` auth docs** *(simplicity, dx, architect)*
    - **Locations:** `app/main.py:86-147`, `app/main.py:676`, `app/main.py:687-725`, `app/main.py:750-753`, `app/main.py:778`, `app/main.py:793-797`, `README.md:75`
    - **Issue:** Hand-written `MCP_TOOLS` (`:687-725`) duplicates and drifts from Pydantic models: `watch_video` drops `include_transcript`/`frame_delivery`/`destination`/`folder_name`; `get_transcript` drops `timestamped`; `download_clip` drops `max_height` (`144..2160`) bounds; `AudioRequest` (`:121-124`) and `WatchRequest` (`:133-142`) lack Pydantic `end > start` validators. `_tool_call`/`initialize` emit `structuredContent` (`:753`, `:778`) and `serverInfo.title` (`:797`) even when negotiating `protocolVersion: "2024-11-05"` (`:676`, `:793`) without declaring `outputSchema`. `README.md:75` omits auth guidance for `claude.ai` custom connectors against Bearer-protected `/mcp`.
    - **Fix:** Derive `inputSchema` from `Model.model_json_schema()` (stripping `proxy_url`), add `end > start` validators to `AudioRequest`/`WatchRequest`, gate `structuredContent`/`title` on `protocolVersion >= "2025-06-18"`, and document `claude.ai` auth/OAuth-proxy requirements.

13. **Orphaned `app/vertex_llm.py` & unwired hand-rolled R2 SigV4 backend** *(simplicity, architect)*
    - **Locations:** `app/vertex_llm.py:1-163`, `Dockerfile:29`, `app/storage.py:124-194`, `requirements.txt:9`
    - **Issue:** `app/vertex_llm.py` has zero code callers anywhere yet ships in the container (`Dockerfile:29`), hardcodes `voltgridnews` (`:29`) and local paths (`:14-15`), shells out to `gcloud`/metadata in `_token()` (`:55-70`) instead of `google.auth.default()` (already in `requirements.txt:9` and `app/storage.py:73,106`), and repeats the identical `raise Unavailable(...)` in both branches (`:116-118`). `app/storage.py:124-194` adds 71 lines of hand-rolled R2 SigV4 unwired in `deploy/deploy_cloudrun.sh` or [[03-Decisions]], with dead `if method == "PUT":` (`:139-140`), unused `payload_hash`/tuple slots in `_r2_presign` (`:129-152`, called only at `:189`), and duplicated signing setup.
    - **Fix:** Remove `app/vertex_llm.py` from `app/` (or use `google.auth.default()` and collapse `:116-118` if retained); remove unwired R2 until needed (or strip dead `_r2_presign` branches and share one `_r2_config()` helper).

14. **Google Drive folder-pin bypass, overbroad Drive scope & object-key `..` traversal** *(security)*
    - **Locations:** `app/storage.py:50-51`, `app/storage.py:55-68`, `app/storage.py:77`, `app/storage.py:99-101`, `app/storage.py:163-165`, `deploy/deploy_cloudrun.sh:18`
    - **Issue:** `upload_gdrive()` requests full `https://www.googleapis.com/auth/drive` scope (`:77`) with `includeItemsFromAllDrives=True` (`:60-61`), while `deploy/deploy_cloudrun.sh:18` defaults to the broad Compute Engine default SA. Any caller `folder_name` bypasses `DRIVE_FOLDER_ID` (`:56`). `_safe_folder()` (`:50-51`) allows `.` and `..`, enabling `folder_name=".."` to produce `rota/../<file>` keys in GCS (`:99-101`) and R2 (`:163-165`).
    - **Fix:** Make `DRIVE_FOLDER_ID` authoritative when set, narrow Drive scope to `drive.file` under a dedicated least-privilege SA, and reject `.`/`..` in `_safe_folder()`.

15. **Missing HTTP security headers, unauthenticated `/health` recon & incomplete MCP error scrubbing** *(security)*
    - **Locations:** `app/main.py:52-60`, `app/main.py:610-617`, `app/main.py:775`
    - **Issue:** No HTTP security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Cache-Control: no-store`) or rate limiting. Unauthenticated `/health` (`:610-617`) triggers TCP probes (`proxy.resolve()`) and exposes egress proxy host/port and storage flags. `_tool_call()` (`:775`) calls `proxy.scrub(...)` without passing `args.get("proxy_url")` (unlike `_execute` at `:381-382`), risking credential leakage in MCP errors.
    - **Fix:** Add security headers middleware; return minimal `{"ok": true}` on unauthenticated `/health`; pass `args.get("proxy_url")` to `proxy.scrub()` at `app/main.py:775`.

16. **Stale `vault/` docs, hardcoded deploy defaults & local-run onboarding gaps** *(dx, architect)*
    - **Locations:** `vault/01-Architecture.md:4-26`, `vault/02-Budget-and-GCP.md:3`, `vault/03-Decisions.md:8`, `deploy/deploy_cloudrun.sh:11-19`, `deploy/deploy_cloudrun.sh:31-38`, `deploy/deploy_cloudrun.sh:55`, `README.md:83-86`, `README.md:115-124`, `README.md:137-138`, `app/storage.py:44`
    - **Issue:** [[01-Architecture]] omits `/watch`, `/mcp`, `POST /proxy-check`, BYO/direct egress, and contradicts `app/proxy.py:168-172` & `README.md:94` by claiming no `PO_TOKEN`/bot-bypass (`:26`). [[03-Decisions]] (`:8`) and `deploy/deploy_cloudrun.sh:55` hardcode `--no-allow-unauthenticated` without reconciling connector setup in `README.md:83-86`. [[02-Budget-and-GCP]] (`:3`) commits personal email, project number, and billing account ID despite MIT release plans (`README.md:142`). `deploy/deploy_cloudrun.sh:11-19` hardcodes author-specific `PROJECT`, `RUNTIME_SA`, and `GCLOUD` paths; `README.md:138` omits exact Secret Manager names (`rota-api-token`, `rota-byo-proxy-url`, `tailscale-authkey`); `README.md:115-124` omits `ffmpeg`/`deno` local prerequisites; and `app/storage.py:44` hardcodes `"gdrive": True` even without Google ADC.
    - **Fix:** Update [[01-Architecture]] and [[03-Decisions]]; redact personal/billing identifiers in [[02-Budget-and-GCP]]; parameterize `deploy/deploy_cloudrun.sh` (`ALLOW_UNAUTHENTICATED`, portable `gcloud`); document secret names and `ffmpeg`/`deno` in `README.md`; check ADC availability before reporting `gdrive: true`.

### Low

17. **Monolithic `app/main.py` & dead/redundant code crumbs** *(simplicity, architect)*
    - **Locations:** `app/main.py:1-859` (`:251`, `:390-393`, `:484`, `:660-666`, `:762-769`), `app/proxy.py:41-43`, `app/proxy.py:135`, `app/proxy.py:170`, `app/storage.py:24`
    - **Issue:** `app/main.py` combines models, media/subtitle pipelines, proxy checks, REST routes, and MCP server in one 859-line file. Dead/redundant code includes: `app/proxy.py:135` (`(TAILSCALE_ENABLED == "1" or port_open(ts)) and port_open(ts)` → just `port_open(ts)`), redundant `choice.mode == "direct"` check at `app/proxy.py:170`, unused `ProxyChoice.active` (`app/proxy.py:41-43`), unused `DESTINATIONS` (`app/storage.py:24`), unused `target` (`app/main.py:484`), unused `skip_ext` param on `_largest_media` (`app/main.py:251`), duplicate range checks in `_clip` (`app/main.py:390-393` already enforced by `ClipRequest._range` at `:110-118`), and duplicated job-ID lookup between `job()` (`:660-666`) and MCP `get_job` (`:762-769`).
    - **Fix:** Delete dead symbols/duplicate checks, share one `_get_job(job_id)` helper, and split `app/main.py` into `models.py`, `media.py`, `mcp.py`, and `routes.py` when refactoring.

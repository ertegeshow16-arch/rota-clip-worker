# Swarm run log: repo-backed review of rota-clip-worker

- Command: cd /workspace/rota-clip-worker && agy --model gemini-4-neon-high --dangerously-skip-permissions --output-format stream-json -p "/swarm ..." (prompt saved in this folder as run-prompt.txt)
- Coordinator conversation: 30643d55-1ab5-41fa-871b-c2f084b570ed, model gemini-4-neon-high (Gemini Neon High)
- Coordinator process duration: 392 s; ended with: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 1h57m10s. (response may be truncated)
- Output: vault/04-Swarm-Review.md (written by the scribe worker), link added to vault/00-Index.md

## Workers (all on gemini-4-neon-high)

| Worker | Conversation | Role file(s) |
| --- | --- | --- |
| architect | e0a46b46-2207-4579-8c9d-8cac3a2b6f38 | .agents/agents/ecc-architect |
| security | 9aceb179-f9a9-4fb4-aa83-69642f443784 | .agents/agents/ecc-security-reviewer |
| simplicity | 0435b244-2b93-4d58-999f-85c452177369 | .agents/agents/karpathy-simplicity-reviewer + ponytail-simplicity-reviewer |
| dx | c2d095a6-d99a-4493-86ea-c05b305109f9 | .agents/agents/impeccable-finish-reviewer |
| scribe | dab7bac7-d4dc-42e0-a86f-b64100aaabb0 | .agents/agents/obsidian-vault-scribe |

## Board transcript (as read by the coordinator)

### #6 - simplicity

@coordinator [done] Read-only simplicity review (Karpathy + Ponytail; assumed load: 1 vCPU / 1 GiB Cloud Run, `--concurrency 1`, scale-to-zero).

1. **High** — `app/vertex_llm.py:1-163`: Orphaned module (zero callers anywhere in `app/`, `entrypoint.sh`, or `workflows/`) still shipped into the container (`Dockerfile:29`), where neither `gcloud` nor `agy` exists. Even standalone, `_token()` (`:55-70`) shells out to `gcloud` and hand-fetches GCE metadata instead of using `google.auth.default()` (already in `requirements.txt:9` and `app/storage.py:72,107`), and `:116-118` repeats the exact same `raise Unavailable(...)` in both branches.
   - **Simplification:** Delete `app/vertex_llm.py` (or move out of `app/` until a route calls it). If kept, replace `_token()` with `google.auth.default()` and collapse `:116-118` to one `raise`.

2. **High** — `app/storage.py:124-194`: 71 lines of hand-rolled AWS SigV4 for Cloudflare R2, which is not wired in `deploy/deploy_cloudrun.sh` or `vault/03-Decisions.md`. `_r2_presign` (`:129-152`) and `upload_r2` (`:160-194`) duplicate endpoint/creds/scope/URI setup; `_r2_presign` is only ever called once (`:189`, `"GET"`), leaving its `if method == "PUT":` branch (`:139-140`), `payload_hash` arg, and `(host, {})` tuple slots dead. `upload_r2` also buffers full clips in RAM (`path.read_bytes()` at `:171`) on a 1 GiB instance.
   - **Simplification:** Remove the unwired R2 backend until needed (-71 lines); or strip dead `method`/`payload_hash`/tuple returns from `_r2_presign` and share one `_r2_config()` helper (-25 lines).

3. **Medium** — `app/main.py:678-725`: `MCP_TOOLS` hand-duplicates the JSON Schemas of `WatchRequest`, `TranscriptRequest`, `ClipRequest`, `AudioRequest`, and `ProxyCheckRequest` (`app/main.py:86-147`) and has already drifted (`watch_video` drops `include_transcript`/`frame_delivery`/`destination`/`folder_name`; `get_transcript` drops `timestamped`; `download_clip` drops `max_height` 144–2160 bounds).
   - **Simplification:** Derive each tool's `inputSchema` from `Model.model_json_schema()` (Pydantic v2 is already installed), stripping `proxy_url` (-40 lines, single source of truth).

4. **Medium** — `app/proxy.py:135,165-170` & `app/main.py:586-587`: `app/proxy.py:135` writes `(TAILSCALE_ENABLED == "1" or port_open(ts)) and port_open(ts)` — logically just `port_open(ts)`, doing two TCP connects when Tailscale env is off and the port is open. `app/proxy.py:170` checks `choice.mode == "direct" or (token and not choice.url)` though `direct` always has `url=None`. `socks5://` -> `socks5h://` is duplicated in `app/proxy.py:165-166` and `app/main.py:586-587`; `ProxyChoice.active` (`app/proxy.py:41-43`) is unused.
   - **Simplification:** Use `if port_open(ts):` (`:135`), `if token and not choice.url:` (`:170`), one `socks5h_url()` helper, and delete `ProxyChoice.active`.

5. **Medium** — `app/db.py:90-95` & `app/main.py:362-386`: Synchronous jobs execute 3 store writes (`queued` -> `running` -> `done`) and `FirestoreStore.update` (`app/db.py:90-95`) does 2 reads + 1 write per call (`ref.get()` -> `ref.update()` -> `ref.get()`), totaling 5 Firestore ops/job even though `_execute` already holds the doc and ignores intermediate returns.
   - **Simplification:** Mutate the `doc` dict in `_execute` and call a single `store.put(job_id, doc)` (`set` / `INSERT OR REPLACE`) at start and finish (-18 lines, 2 Firestore ops/job instead of 5).

6. **Low** — `app/main.py:251,390-393,484,660-666,762-769` & `app/storage.py:24`: Dead/duplicate crumbs: unused local `target` (`app/main.py:484`), unused `skip_ext` param on `_largest_media` (`:251`), unused `DESTINATIONS` (`app/storage.py:24`), `_clip` (`app/main.py:390-393`) re-checking range bounds already enforced by `ClipRequest._range` (`:110-118`), and duplicated job-ID regex + lookup between `job()` (`:660-666`) and MCP `get_job` (`:762-769`).
   - **Simplification:** Delete the unused symbols and duplicate range checks; share one `_get_job(job_id)` helper (-15 lines).

Lean: ~140–310 lines removable (depending on whether `vertex_llm.py` and R2 are deleted vs trimmed).
Not checked: live Cloud Run / Firestore / yt-dlp runtime execution (strictly read-only static review).

### #7 - architect

@coordinator [done] Read-only architecture review of `README.md`, `vault/01-Architecture.md`, and `app/*.py` (6 findings):

1. **[HIGH] Blocking asyncio event loop on `/mcp`** — `app/main.py:817-828` (via `_handle_rpc` `:785-813`, `_tool_call` `:746-778`, `_execute` `:362-386`, `_run` `:151-152`)
   - **Issue:** `async def mcp_post` runs blocking `subprocess.run` (`yt-dlp`, `ffmpeg`, `curl`, up to `JOB_TIMEOUT=1500s`) and sync DB/HTTP I/O directly on uvicorn's event loop (including across JSON-RPC batches at `:822-824`). Any in-flight MCP media call freezes `/health` (triggering Cloud Run restarts), stalls `/jobs/{job_id}`, and queues concurrent callers instead of returning `429 busy`.
   - **Recommendation:** Offload `_handle_rpc` via `anyio.to_thread.run_sync` (or use a sync route) and cap/reject multi-tool JSON-RPC batch arrays.

2. **[HIGH] Container OOM risk on 1 GiB Cloud Run (`/tmp` tmpfs + buffered R2 uploads)** — `app/main.py:370,408-418`, `app/storage.py:171`, `README.md:137`
   - **Issue:** Cloud Run mounts `/tmp` on in-memory `tmpfs` counted against `--memory 1Gi` (`README.md:137`). `_clip` keeps both raw downloaded media and the ffmpeg output in `/tmp` simultaneously (`app/main.py:408-418`, up to 10-min `1080p` clips), and `upload_r2` buffers the entire file in RAM via `path.read_bytes()` (`app/storage.py:171`) alongside `tailscaled`, uvicorn, and `ffmpeg`.
   - **Recommendation:** Stream R2 PUT uploads from disk (streaming SHA-256 or `UNSIGNED-PAYLOAD`), delete intermediate media immediately after transcode/remux, and lower clip size defaults or raise memory to `>=2Gi`.

3. **[HIGH] Job persistence fragility (Firestore 1 MiB cap, stuck `"running"` jobs, multi-instance SQLite split-brain)** — `app/main.py:373-377,529-546`, `app/db.py:35,90-95,119`
   - **Issue:** `_execute` writes the full `result`—including up to 12 base64 inline JPEGs (`app/main.py:541-546`) plus 200 KB text and 5,000 segments (`:529-530`)—into one Firestore document, risking Firestore's 1 MiB limit and failing post-work. On `HTTPException` (`:376-377`), `_execute` re-raises without updating the record, leaving jobs stuck in `"running"`. `FirestoreStore.update` (`app/db.py:90-95`) performs 3 non-atomic round trips, and silent fallback to `/tmp/rota_jobs.sqlite3` (`:35,119`) breaks `GET /jobs/{job_id}` across `max-instances 2` (`README.md:137`) and scale-to-zero restarts.
   - **Recommendation:** Strip inline `data_uri` blobs (and bound stored segments) before persistence; mark jobs `"error"` before re-raising `HTTPException`; fail fast when `JOB_STORE=firestore` is required in multi-instance Cloud Run.

4. **[HIGH] Multiplicative `yt-dlp` spawning & unbounded timeout in `_keyframes` + `_run_ytdlp`** — `app/main.py:156-201,476-503`
   - **Issue:** `_keyframes` (`:482-491`) spawns a fresh `yt-dlp` + Deno pipeline per keyframe (up to 12) and `_run_ytdlp` (`:179-201`) restarts its 3-client cascade (`default,mweb,web_embedded`) from `default` on every frame—up to 36+ `yt-dlp` invocations per `/watch` call, each with `timeout=180` (`:491`) and no shared job deadline (exceeding `JOB_TIMEOUT=1500s` and connector HTTP timeouts).
   - **Recommendation:** Reuse the stream URL and working `player_client` discovered in `_probe_info` (or fetch one `<=480p` stream/window once), seek with `ffmpeg -ss`, and enforce a single shared deadline across retries and frames.

5. **[HIGH] Egress policy bypass, SSRF vector on `proxy_url`, and silent upload failures** — `app/proxy.py:104-108,116-156`, `app/storage.py:217-218`, `app/main.py:374-375,778`
   - **Issue:** `REQUIRE_PROXY=1` is enforced only in `proxy_mode="auto"` (`app/proxy.py:139`), so callers can bypass it via `proxy_mode="direct"` (`:156`). With `ALLOW_REQUEST_PROXY_URL=1`, `validate_proxy_url` (`:104-108`) lacks loopback/RFC1918/metadata (`169.254.169.254`) blocking, enabling SSRF. Additionally, `store_file` (`app/storage.py:217-218`) returns `storage="not-uploaded"` instead of raising on failure, so `_execute` marks the job `"done"` (and MCP `isError=False`, `app/main.py:778`) even though the file is deleted in `finally`.
   - **Recommendation:** Enforce `REQUIRE_PROXY=1` across all modes (reject `direct`), block private/loopback/link-local resolved IPs in `validate_proxy_url`, and raise on upload failure when `destination != "none"`.

6. **[MEDIUM] Monolithic `app/main.py`, REST/MCP schema drift, dead `vertex_llm.py`, and architecture doc drift** — `app/main.py:1-859` (`:105-143,687-731`), `app/vertex_llm.py:1-163`, `vault/01-Architecture.md:1-27`, `README.md:83-87,137-138`
   - **Issue:** `app/main.py` mixes models, media pipeline, subtitle parsing, proxy checks, REST routes, and hand-maintained `MCP_TOOLS` (`:687-731`) that drift from Pydantic schemas (e.g., `watch_video` omits `frame_delivery`/`include_transcript`/`destination`; `AudioRequest:121-124` and `WatchRequest:133-143` omit `end > start` Pydantic validation present in `ClipRequest:105-118`). `app/vertex_llm.py` is unused dead code with hardcoded `voltgridnews` (`:29`) and local paths (`:14-15`). `vault/01-Architecture.md` omits `/watch`, `/mcp`, `POST /proxy-check`, and contradicts `app/proxy.py:169` / `app/main.py:220` by claiming no `PO_TOKEN`/bot-bypass (`:26`), while `README.md:83-87` vs `:137-138` leaves `--no-allow-unauthenticated` vs external AI connectors unresolved.
   - **Recommendation:** Split `app/main.py` into `models.py`, `media.py`, `mcp.py`, and `routes.py`; derive MCP schemas from Pydantic models; remove `app/vertex_llm.py` from `app/`; reconcile `vault/01-Architecture.md` and `README.md`.

### #8 - dx

@coordinator [done] DX/docs/MCP/OpenAPI review complete (read-only; backend/docs scope — no visual UI/.impeccable captures applicable).

disposition: fix

1. **OpenAPI auth & schema defects break ChatGPT Custom GPT Actions and Swagger UI** — Severity: High
   - Locations: `app/main.py:67`, `app/main.py:609-666`, `app/main.py:842-855`, `README.md:30`, `README.md:77-81`
   - Issue: `require_token` (`app/main.py:67`) uses raw `Header(...)` instead of `HTTPBearer`, emitting a duplicate `authorization` header param on every protected op alongside `bearerAuth` (`app/main.py:847-849`). Global `schema["security"] = [{"bearerAuth": []}]` (`app/main.py:850`) wrongly marks `GET /health` (`app/main.py:609`) as authenticated despite `README.md:30`. All routes return untyped `dict[str, Any]` (`app/main.py:610-666`), producing empty `{}` response schemas. `schema["servers"]` (`app/main.py:851-853`) is omitted unless `PUBLIC_BASE_URL` is set (undocumented in `README.md` and unset by default in `deploy/deploy_cloudrun.sh`), breaking ChatGPT "Import from URL" (`README.md:79`).
   - Improvement: Replace `Header(...)` with `fastapi.security.HTTPBearer(auto_error=False)` and drop global `schema["security"]` so `/health` stays public; add Pydantic `response_model` schemas for all routes; document `PUBLIC_BASE_URL` in `README.md` (or populate `servers` dynamically from the request URL when unset).

2. **`README.md` misstates `/watch` response shape & REST endpoints return HTTP 200 on failed jobs** — Severity: High
   - Locations: `README.md:32-40`, `app/main.py:362-386`
   - Issue: `README.md:39-40` says `POST /watch` returns top-level `metadata`, `transcript`, and `keyframes`, whereas `_execute()` (`app/main.py:362-386`) wraps every `/watch`, `/clip`, `/audio`, and `/transcript` response in a job envelope `{id, kind, status, request, result: {...}, created_at, updated_at}`. Worse, when yt-dlp/ffmpeg/subtitles fail or time out (`app/main.py:378-382`), REST routes return HTTP 200 OK with `status: "error"` (while `_choose()`/`_job_lock` raise HTTP 400/429/503), causing naive REST clients to treat failures as successes.
   - Improvement: Show a real job-envelope JSON response in `README.md` and return proper 4xx/5xx HTTP status codes on failed jobs (including `job_id` in the payload), or explicitly document the HTTP 200 `status: "error"` contract.

3. **Silent `frame_delivery: "storage"` fallback trap in `WatchRequest`** — Severity: Medium-High
   - Locations: `README.md:40`, `app/main.py:133-142`, `app/main.py:539-545`
   - Issue: `README.md:40` tells callers to get storage links by passing `"frame_delivery": "storage"`. Because `WatchRequest.destination` defaults to `"none"` (`app/main.py:142`) and `_watch()` checks `if req.frame_delivery == "storage" and storage.normalize(req.destination) != "none":` (`app/main.py:539`), sending `"frame_delivery": "storage"` alone silently ignores storage upload and returns large inline base64 JPEGs with no warning or error.
   - Improvement: Add a Pydantic validator on `WatchRequest` to either auto-promote `destination` from `"none"` to `"auto"` when `frame_delivery == "storage"` or return HTTP 422 requiring a non-`none` `destination`; update `README.md:40` to show both fields.

4. **MCP tool schemas lag REST models & `claude.ai` connector auth guidance is incomplete** — Severity: Medium-High
   - Locations: `app/main.py:121-125`, `app/main.py:676`, `app/main.py:687-725`, `app/main.py:753`, `app/main.py:778`, `app/main.py:797`, `README.md:75`
   - Issue: In `MCP_TOOLS`, `watch_video` (`app/main.py:688-697`) omits `include_transcript`, `frame_delivery`, `destination`, and `folder_name` (even though `_tool_call` passes `**args` to `WatchRequest` at `app/main.py:750`); `get_transcript` (`app/main.py:698-703`) omits `timestamped`; `download_clip`/`download_audio` (`app/main.py:704-720`) drop `max_height` bounds (`144..2160`) and `start`/`end` constraints (`AudioRequest` at `app/main.py:121-125` also lacks a Pydantic `end > start` validator). `_tool_call` emits `structuredContent` (`app/main.py:753,778`) and `serverInfo.title` (`app/main.py:797`) even when negotiating `protocolVersion: "2024-11-05"` (`app/main.py:676`) and without declaring `outputSchema`. `README.md:75` tells users to add `https://YOUR-SERVICE/mcp` as a `claude.ai` custom connector without addressing auth (`claude.ai` custom connectors cannot send static custom `Authorization: Bearer` headers, resulting in 401).
   - Improvement: Derive MCP `inputSchema` from the Pydantic request models (and add `end > start` validation to `AudioRequest`), gate `structuredContent`/`title` on `protocolVersion >= "2025-06-18"` (or declare `outputSchema`), and document the auth/OAuth-proxy requirement for `claude.ai` custom connectors at `README.md:75`.

5. **`vault/` project memory is stale and contradicts `README.md` and `app/main.py`** — Severity: Medium
   - Locations: `vault/01-Architecture.md:4-26`, `vault/03-Decisions.md:8`, `vault/02-Budget-and-GCP.md:3`
   - Issue: `vault/01-Architecture.md:14-21` omits `POST /watch`, `POST /mcp`, `POST /proxy-check`, `/openapi.json`, and `/docs`, and its diagram (`vault/01-Architecture.md:4-11`) omits BYO/direct egress. `vault/01-Architecture.md:26` claims no PO token support (*"Çerez, PO token veya bot kontrolü aşma yok"*), directly contradicting `README.md:94`, `.env.example:23-24`, and `app/proxy.py:168-172`. `vault/03-Decisions.md:8` locks in `--no-allow-unauthenticated` without reconciling `README.md:83-86`'s connector incompatibility warning. `vault/02-Budget-and-GCP.md:3` also commits personal email, GCP project number, and billing account ID despite `README.md:142` targeting MIT release.
   - Improvement: Refresh `vault/01-Architecture.md` to match the dual REST/MCP architecture, egress modes, and `PO_TOKEN` policy; reconcile connector auth in `vault/03-Decisions.md`; redact personal/billing IDs in `vault/02-Budget-and-GCP.md`.

6. **Deploy, timeout, and local-run onboarding traps across docs and scripts** — Severity: Medium
   - Locations: `README.md:83-86`, `README.md:115-138`, `deploy/deploy_cloudrun.sh:11-19,31-38,53-55`, `app/main.py:40`, `.env.example:55`, `app/storage.py:42-46`
   - Issue: `deploy/deploy_cloudrun.sh:55` hardcodes `--no-allow-unauthenticated` (conflicting with connector setup in `README.md:83-86`) and author-specific defaults (`PROJECT=voltgridnews`, `RUNTIME_SA=301261432106-...`, `GCLOUD=/workspace/voltgrid-dual-gpu/...` at `deploy/deploy_cloudrun.sh:11-19`). `README.md:138` omits the required Secret Manager secret names (`rota-api-token`, `rota-byo-proxy-url` from `deploy/deploy_cloudrun.sh:31,38`). `JOB_TIMEOUT_SECONDS=1500` (`app/main.py:40`, `.env.example:55`) exceeds Cloud Run's `--timeout 900` (`deploy/deploy_cloudrun.sh:53`), leaving timed-out jobs stranded in `status: "running"`. `README.md:115-124` omits `ffmpeg`/`deno` local prerequisites, and `app/storage.py:44` hardcodes `"gdrive": True` in `/health` even locally without Google credentials.
   - Improvement: Add an `ALLOW_UNAUTHENTICATED` flag and portable `gcloud` lookup in `deploy/deploy_cloudrun.sh`; align `JOB_TIMEOUT_SECONDS <= 840`; list exact secret names plus `ffmpeg`/`deno` prerequisites in `README.md`; check Google ADC availability before reporting `storage.gdrive: true`.

keep: Preserve the single-container dual-surface (MCP + OpenAPI) simplicity, credential redaction in `/proxy-check`, and concise curl/MCP snippets in `README.md`.

### #9 - security

@coordinator [done] Read-only security review of `app/*.py` and related config complete (baseline checks passed: no hardcoded secrets found in `app/*.py`, `db.py` SQLite queries are parameterized, `require_token` uses `hmac.compare_digest` and fails closed on missing `API_BEARER_TOKEN`). 6 concrete findings:

1. **[HIGH] SSRF & internal network probing via unvalidated `proxy_url` + case-sensitive `socks5://` rewrite**
   - `app/proxy.py:27,104-109,126-131,164-167`, `app/main.py:583-589`
   - Issue: When `ALLOW_REQUEST_PROXY_URL=1` is enabled, `validate_proxy_url()` only checks scheme and non-empty hostname—no DNS/IP filtering blocks loopback (`127.0.0.0/8`, `::1`), RFC1918, Tailnet CGNAT (`100.64.0.0/10`), or GCP metadata (`169.254.169.254`, `metadata.google.internal`). `curl --proxy` and `yt-dlp --proxy` connect and reflect `proxy_ip`/`proxy_error`. `PROXY_SCHEMES` also permits `socks4` (local DNS), and `startswith("socks5://")` is case-sensitive (`SOCKS5://` leaks local DNS).
   - Remediation: Remove `socks4`; lowercase scheme before `socks5://`->`socks5h://`; resolve hostname and block loopback, link-local, RFC1918, CGNAT, private IPv6, and `*.internal` (or enforce an explicit proxy host allowlist).

2. **[HIGH] `REQUIRE_PROXY=1` egress policy bypass via per-request `proxy_mode: "direct"`**
   - `app/proxy.py:112-157` (`app/proxy.py:139-140,157`)
   - Issue: `_require_proxy()` is only checked inside `if chosen == "auto":`. Any authenticated caller sending `"proxy_mode": "direct"` falls through to `return ProxyChoice("direct", None, source)` at line 157, bypassing `REQUIRE_PROXY=1` and `PROXY_MODE=tailscale|byo` and forcing direct container egress.
   - Remediation: Enforce `if _require_proxy(): raise ProxyError(...)` whenever `chosen == "direct"`, and optionally disable per-request `proxy_mode` overrides unless explicitly enabled.

3. **[HIGH] Full secret env inheritance & unpinned runtime remote JS execution in media subprocesses**
   - `app/main.py:151-152,219-220`, `entrypoint.sh:27,56`, `Dockerfile:16`
   - Issue: `_run()` spawns `yt-dlp`/`deno`/`ffmpeg`/`curl` without a scrubbed `env`, inheriting all server secrets (`API_BEARER_TOKEN`, `BYO_PROXY_URL`, `R2_SECRET_ACCESS_KEY`, `PO_TOKEN`, and `TAILSCALE_AUTHKEY` which `entrypoint.sh:56` never unsets). Concurrently, `_ytdlp_base()` defaults to `--remote-components ejs:github` (fetching and executing floating remote JS in `deno` on every job; `Dockerfile:16` also downloads unpinned Deno `latest` without SHA-256 verification). `entrypoint.sh:27` and `app/proxy.py:167`/`app/main.py:588` also expose `TAILSCALE_AUTHKEY` and proxy credentials in process argv.
   - Remediation: Pass a minimal `env` allowlist (`PATH`, `HOME`, `TMPDIR`, `LANG`) in `_run()`; `unset TAILSCALE_AUTHKEY` in `entrypoint.sh` before `exec uvicorn` (pass auth key via env/file rather than `--auth-key` argv); pin Deno with checksum verification and disable/pin `YTDLP_REMOTE_COMPONENTS`.

4. **[HIGH] Loose YouTube URL / extractor / output-template / subtitle-regex validation (SSRF, path/template injection, ReDoS)**
   - `app/main.py:79-83,128,138,214-221,327-329,396-398,429-431`
   - Issue: `_check_youtube()` allows cleartext `http://` and arbitrary YouTube paths/ports (e.g., `/redirect?...`), while `_ytdlp_base()` omits `--ies youtube` and `--proto https` (and calls omit `--` before `url`), permitting redirect-based SSRF or fallback to non-YouTube extractors. Raw `info.get("id")` (`vid`) is interpolated directly into `-o` output paths (`app/main.py:398,431`) without `_safe_name(vid)`, creating a path-traversal / yt-dlp template-injection sink if a non-YouTube extractor runs. `languages`/`lang` (`app/main.py:128,138,327-329`) lack format/count validation before passing as `yt-dlp --sub-langs` regexes (ReDoS / unbounded downloads).
   - Remediation: Require `https://` only with no userinfo/ports and strict YouTube video URL/ID validation; pass `--ies youtube` and `--` before `url`; sanitize `vid` via `_safe_name()` (or `%(id)s` + `--restrict-filenames`); validate `languages`/`lang` as bounded BCP-47 tags (`^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$`).

5. **[MEDIUM] Google Drive folder-pin bypass, overbroad Drive scope & object-key `..` traversal**
   - `app/storage.py:50-51,55-68,77,99-101,163-165`, `deploy/deploy_cloudrun.sh:18`
   - Issue: `upload_gdrive()` requests full `https://www.googleapis.com/auth/drive` scope (`app/storage.py:77`) and queries `includeItemsFromAllDrives=True`; even when `DRIVE_FOLDER_ID` is configured (`app/storage.py:56`), any caller `folder_name` bypasses it and targets/creates arbitrary folders accessible to the runtime SA (which `deploy/deploy_cloudrun.sh:18` defaults to the broad Compute Engine default SA). `_safe_folder()` (`app/storage.py:50-51`) allows `.` and `..`, letting `folder_name=".."` produce `rota/../<file>` object keys in GCS (`app/storage.py:99-101`) and R2 (`app/storage.py:163-165`).
   - Remediation: Make `DRIVE_FOLDER_ID` authoritative when set (ignore caller `folder_name` or constrain subfolders inside it); narrow Drive scope to `drive.file` and use a dedicated least-privilege runtime SA; reject `.`/`..` in `_safe_folder()` (e.g., `^[A-Za-z0-9][A-Za-z0-9 _-]{0,99}$`).

6. **[MEDIUM] Missing security headers & MCP `Origin` check, unauthenticated recon, unbounded MCP batching & incomplete error scrubbing**
   - `app/main.py:52-60,610-617,775,817-828,849`
   - Issue: No HTTP security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Cache-Control: no-store`, CSP) or rate limiting. `/mcp` (`app/main.py:817-828`) lacks MCP Streamable HTTP `Origin` validation (DNS rebinding), accepts unbounded JSON-RPC batch arrays, and executes blocking `_handle_rpc` directly on the `async` event loop. Unauthenticated `/health` (`app/main.py:610-617`) exposes egress proxy host/port and storage config (and triggers TCP probes), while unauthenticated `/openapi.json` (`app/main.py:849`) discloses Secret Manager name `rota-api-token`. `_tool_call()` (`app/main.py:775`) calls `proxy.scrub(...)` without `args.get("proxy_url")` (unlike `app/main.py:381-382`), risking credential leakage in MCP errors.
   - Remediation: Add security headers middleware and rate limiting; validate `Origin`, cap MCP batch size, and run `_handle_rpc` in a threadpool; return minimal `{"ok": true}` from `/health`, strip secret names from OpenAPI (and gate `/docs` in prod); pass `args.get("proxy_url")` to `proxy.scrub()` at `app/main.py:775` and return generic client errors.

### #post - coordinator

@scribe All four reviewers have posted [done]: #6 (simplicity), #7 (architect), #8 (dx), and #9 (security). Proceed with Phase 2:
1. Read #6, #7, #8, and #9 via read_board.
2. Verify each finding directly against the files and line numbers in /workspace/rota-clip-worker, drop duplicates and any unverified claims, and rank the consolidated findings.
3. Write vault/04-Swarm-Review.md as an Obsidian note with:
   - YAML frontmatter (title, date: 2026-12-27, swarm members with their source repo from .agents/rul…

## Note

The scribe finished and wrote the vault note at 21:03 (UTC+3). The coordinator's own final summary turn then failed because the Gemini five-hour limit reached 0% (resets 23:00 UTC+3). The worker results and the vault note were already complete.

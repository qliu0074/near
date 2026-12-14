# Near Companion · v0.2

An independent full-stack AI companion application with explicit memory, hybrid retrieval and auditable usage controls.

## Quick start

### Windows / Local development without Docker

Requires Python 3.10+ with SQLite 3.35+ and Node.js 20.9+ (Node 22 recommended). Run from the project root:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r api/requirements.txt
cd web
npm ci
cd ..
.\.venv\Scripts\python.exe scripts/run-local.py --build
```

If `py` cannot find Python, use the full path to your installed `python.exe` for the first command.
Open http://localhost:3000. Sign-in codes appear on the login page; demo chat needs no API key.
The launcher migrates `.local/near.db` and starts the API, cleanup worker, and built frontend. Press Ctrl+C to stop them together.
Omit `--build` on subsequent runs unless you have changed the frontend. Normal startup reads the AI provider from `.env`; `--provider mock` explicitly selects demo mode. Smoke/browser tests always use mock. The launcher does not overwrite `.env`.
Standard chat searches saved memories locally by keyword. Use Compose below for PostgreSQL, SMTP and Elasticsearch vector retrieval.

Run `scripts/run-local.py --check-config` with the virtual environment's Python to check API configuration and the optional tokenizer before any migration or provider call. The launcher also runs this check automatically. Smoke and browser checks ignore the project's private `.env` and use a temporary database.

```powershell
# Run HTTP checks in a temporary database, then stop services and clean up.
.\.venv\Scripts\python.exe scripts/run-local.py --smoke
# Run desktop, mobile-layout, cross-device, and PWA checks using installed Edge.
$env:NEAR_BROWSER_CHANNEL = 'msedge'
.\.venv\Scripts\python.exe scripts/run-local.py --browser
# Time eight mock turns from click to visible text and history confirmation.
.\.venv\Scripts\python.exe scripts/run-local.py --latency
```

Without Edge, run `npx playwright install chromium` in `web` and leave `NEAR_BROWSER_CHANNEL` unset.
On Linux/macOS use the same launcher with `.venv/bin/python`.

### Local streaming load check

Run the following against a built frontend. The launcher starts a single API process, a cleanup worker and the local web proxy. It ignores private settings and uses mock replies with a fresh SQLite database. Add `--build` after frontend changes.

```powershell
.\.venv\Scripts\python.exe scripts/run-local.py --load-test
.\.venv\Scripts\python.exe scripts/run-local.py --load-test --load-levels 1,4,8,16,32 --load-rounds 5
```

The default is three rounds at each of the five levels above. Each round sends one simultaneous request per test account and waits for all streams to end. Each level gets a new group of users. The launcher raises the temporary mock site budget to 20 million tokens to keep this measurement within the quota. Choose 1–64 requests per round, 1–10 rounds per level and at most 1,500 requests overall.

Each JSON report includes HTTP statuses, errors, successful replies per second, and median and nearest-rank p95 milliseconds to first non-whitespace text and stream end. Only complete, non-replayed replies matching all streamed text count as successes. Any failure produces a nonzero exit after all levels. To exercise overload and recovery, use `--load-test --load-levels 48,4` and expect some 503 responses at 48. No background sync streams are held open. Production capacity depends on the database, proxy, sync connections and provider latency.

### Real chat with Alibaba Cloud Model Studio (Singapore)

Set these values in the project-root `.env` file. Keep the API key private and use a key created in the Singapore region:

```dotenv
AI_PROVIDER=qwen
QWEN_API_KEY=
QWEN_BASE_URL=https://{WorkspaceId}.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1
QWEN_CHAT_MODEL=qwen-plus
```

Replace `{WorkspaceId}` with your actual workspace ID and fill in `QWEN_API_KEY`. The endpoint format follows the [official Alibaba Cloud documentation](https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope).

```powershell
.\.venv\Scripts\python.exe scripts/run-local.py --provider qwen --check-config
.\.venv\Scripts\python.exe scripts/run-local.py --provider qwen
```

Stop an already running local server with Ctrl+C first. Configuration checks do not call the model or validate the key remotely. Real chat, profile generation, and topic suggestions use your model quota. Local sign-in still uses visible development codes, and local mode does not run Elasticsearch.

For an **opt-in paid check**, run `.\.venv\Scripts\python.exe scripts/run-local.py --live-qwen`. This uses the configured Qwen endpoint for one fictional profile and six sequential Standard chat turns on a temporary account and database. It prints synthetic replies for human review, verifies the saved conversation and usage, and measures first text and stream completion through the built proxy. Run it separately from mock checks. Repeating this command incurs new usage.

### Docker Compose

```bash
cp .env.example .env
# Configure server-side Qwen variables privately, or keep AI_PROVIDER=mock.
docker compose up --build
```

Open http://localhost:3000. Compose runs database migrations and initializes the search mapping before starting the API.

The source package excludes private credentials, local databases and dependencies. An existing private configuration should not be overwritten with the example.

For local verification without Docker:

```bash
python3 -m venv .venv
.venv/bin/pip install -r api/requirements.txt
cd api
../.venv/bin/python -m alembic upgrade head
AI_PROVIDER=mock EMAIL_MODE=development ../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
# In another terminal, from the repository root:
cd web
npm ci
npm run dev
```

The standalone fallback uses SQLite for development. PostgreSQL is the deployment database. Verify concurrency on PostgreSQL before rollout.

## Architecture

The interface, emails, installation flow, generated profiles, and topic suggestions use English. Chat accepts Unicode text and instructs the real model to follow the user's language or explicit language preference. Existing user content is preserved. Mock mode uses a fixed English demo reply, not a multilingual model.

The frontend uses feature components and hooks, deduplicated reads, a 15-second in-memory cache, session invalidation, local retry controls, and PWA installation/offline support. See [Frontend architecture](web/ARCHITECTURE.md).

 | Layer | Technology and responsibility |
| --- | --- |
 | Web | Next.js, React, strict TypeScript; same-origin API proxy, streamed chat and EventSource sync |
 | API | FastAPI, Pydantic, SQLAlchemy; authentication, ownership, lifecycle, admission and accounting |
 | Business data | PostgreSQL; users, hashed sessions, companions, messages, memories, budgets and durable events |
 | Retrieval | Local SQLite keyword matching or Elasticsearch dense_vector + cosine kNN, CJK BM25, application-side RRF |
 | Background work | Celery + Redis; leased database outbox, vector ingestion, retention |
 | Models | Qwen-compatible chat and embedding endpoints; profile review/generation and optional topics |
 | Delivery | Alembic migrations, Dockerfiles, Compose, pytest, TypeScript checks and HTTP smoke tests |

The project uses ordinary framework dependencies, without Supabase, Cloudflare application hosting, pgvector or an agent framework.

## Implemented behavior

### Conversation style

The server loads `api/app/chat_style.md` into every chat system prompt, for both streamed and non-streamed replies. This application-level conversation guide encourages specific, natural responses, fewer stock reassurances and unnecessary follow-up questions, context-aware personality, and language-appropriate phrasing. It preserves truthful AI identity and does not invent shared experiences. Edit the English guide and restart the API to change the style; the guide's language does not force English chat. Docker includes the file with the application code.

The guide adds input tokens and is included in the existing reservation estimate. Mock mode still produces its fixed demo reply. Automated tests verify prompt delivery and accounting, not subjective model quality. Evaluate real Qwen replies with short venting messages, direct factual questions, corrections, multi-turn conversations, and multiple languages before judging the style. Model connectivity must work before these rules can affect replies.

- Email-code registration/login, single-use codes, attempt limits, HMAC code hashes, hashed sessions, HttpOnly cookies, Origin/CSRF checks, current-device and all-device logout.
- Real SMTP adapter and explicitly marked local test mailbox. Real email requires SMTP settings; development mode displays the code and sends no email.
- Human/animal companions, fictional identity declaration, Qwen-reviewed original backgrounds, editable versioned profiles, optional three-topic suggestions.
- Streaming replies, paged history, explicit memory consent/deletion, private archive/restore, account export/deletion and companion deletion.
- Real-time device notifications with persisted cursors, reconnect and session revocation. Finalized messages synchronize; intermediate generated tokens are shown only on the initiating device.
- Standard mode searches saved memories and includes up to 12 recent messages. Fast mode skips retrieval and includes up to 4 messages. Long conversations drop the oldest turns from the prompt first, preserving the new message and stored history.

Portrait generation remains intentionally unconfigured: the button is disabled, the endpoint returns 503 and no quota is consumed. The schema reserves an initial-plus-three-revisions limit, but actual image generation, storage and quota settlement are not enabled.

## Retrieval and privacy

The mode selector reflects the configured search method, also reported as `memory_search` by `/v1/me`. Set `MEMORY_TOKEN_BUDGET=0` to disable recall in chat. Fast mode always skips memory search.

### Local SQLite

In development with SQLite and no Elasticsearch, Standard mode ranks explicitly saved excerpts from the active user and companion by distinct matching words and adjacent character pairs for Chinese, Japanese and Korean. It checks the first 400 characters of each excerpt, skips deleted records and sources already in recent history, and keeps up to `FUSION_CANDIDATES` for context selection.

The first lookup builds an in-memory inverted index. Each later search reads eligible IDs and versions from SQLite, discards obsolete entries, and tokenizes new or changed excerpts. It counts matches through the index, then reads the top results with ownership, deletion and version checks. The metadata pass still scales with the number of eligible memories. The cache holds IDs, versions and keyed term digests. It keeps up to four user/companion pairs per API process and clears on shutdown. Each pair can hold 120,000 term-to-memory links. Uncached excerpts still participate in scoring. Above 10,000 eligible memories, search falls back to the original batched scan.

Local search makes no embedding or rerank calls. With Qwen enabled, matched excerpts enter the normal chat prompt and count toward chat usage. Mock mode still returns a fixed demo response.

### Elasticsearch

1. Explicitly saved source messages become memory records; a transaction writes both the record and an outbox event.
2. A worker creates a metered embedding and indexes its vector, text, owner, companion, model and version in Elasticsearch.
3. Normal chat embeds the current query, retrieves BM25 and cosine-kNN candidates with matching ownership/deletion filters, then fuses rankings using RRF.
4. The API rechecks candidate ownership and deletion in PostgreSQL, deduplicates excerpts, optionally reranks, and places up to `MEMORY_LIMIT` short memory excerpts (default five) into the Qwen prompt.

With no active memories for the current companion, chat skips the search and query embedding. Set `QWEN_EMBEDDING_MODEL=` explicitly to run keyword-only Elasticsearch indexing and search. Omitting the variable selects the default embedding model. Optional reranking is configured independently.

Vector search runs only in Elasticsearch. PostgreSQL temporarily caches operation results, including embedding arrays, for paid-call idempotency; it does not perform vector search and needs no vector extension.

Hybrid retrieval has independent `BM25_CANDIDATES` (20), `KNN_CANDIDATES` (20), and `KNN_NUM_CANDIDATES` (100) limits. RRF keeps up to `FUSION_CANDIDATES` (40) unique IDs. The API rechecks ownership and deletion in the database, removes empty and duplicate memory excerpts (Unicode/whitespace normalized, case insensitive), and selects `MEMORY_LIMIT` (5, maximum 10) memories. Either search branch can fail independently; the surviving branch supplies candidates. If both fail, chat continues without memory with the existing streamed warning.

### Context selection

Both search paths use the same token budget. `CONTEXT_SELECTION=dp` (default) solves the 0/1 knapsack problem with token and item-count constraints. Utility is the reciprocal of retrieval or rerank position (`1 / rank`). The optional `greedy` strategy selects by utility per token. Both preserve rank order in the prompt.

The exact selector stops as soon as the highest-ranked set fits. Otherwise, it skips a candidate if at least `MEMORY_LIMIT` higher ranks cost no more. For each item-count limit, sparse dynamic programming stores only the capacities where the preferred selection changes. Equal scores favor earlier ranks. This keeps the exact additive objective while avoiding a dense table for every token budget.

`MEMORY_TOKEN_BUDGET=2048` bounds added memory context (0 disables recall, maximum 8192). The system instructions, profile, current message, recent history and maximum output are budgeted first. A final check of the serialized prompt can trim the lowest-ranked selected memories to meet both the memory budget and the 24,000-unit full-context cap.

Without `QWEN_TOKENIZER_PATH`, counts use conservative UTF-8 byte estimates including JSON overhead. To count text tokens with a matching Qwen vocabulary, point this setting at a trusted, local `tokenizer.json` for your model. The pinned Hugging Face tokenizers dependency loads it without network downloads and disables saved truncation/padding. An invalid configured file fails startup. For Docker, bind-mount it read-only at a container path and set the variable to that path. The default Compose files do not mount a tokenizer. Vocabulary counts plus a serialization margin do not reproduce the provider's hidden chat template. The existing conservative billing reservation is retained, and provider-reported actual usage remains authoritative.

### Optional Elasticsearch result reranking

Optional reranking runs after database authorization and deduplication, before final selection. Set `RERANK_ENABLED=true`, `RERANK_MODEL=gte-rerank-v2`, and `RERANK_URL` to the full HTTPS DashScope endpoint ending in `/api/v1/services/rerank/text-rerank/text-rerank`. Set `RERANK_API_KEY` for that endpoint's region, or leave it empty to use `QWEN_API_KEY`. Alibaba lists gte-rerank-v2 in Beijing and qwen3-rerank in Singapore; the legacy gte-rerank model is retired. Choose a model your region supports. See the [native rerank API](https://www.alibabacloud.com/help/en/model-studio/text-rerank-api). The chat-compatible endpoint is not a rerank endpoint. Private `.env` files are never updated automatically.

`RERANK_CANDIDATES` (20) bounds the RRF prefix sent for reranking and `RERANK_TIMEOUT_SECONDS` (10) bounds network operations. Only 400-character excerpts are sent. Conservative UTF-8 byte bounds limit each request to 30,000 estimated tokens, including the repeated query. Empty/singleton sets, mock mode, and oversized queries skip reranking. Unreturned candidates retain RRF order after the ranked results. A confirmed provider rejection falls back to RRF. Malformed ranking with valid usage is charged once and also falls back. Timeouts, ambiguous failures, or missing usage stop the request and retain the reservation for reconciliation, just like embeddings. No uncertain paid call is silently retried. Rerank usage shares user/site budgets and idempotent operation caching. Logs omit content, credentials and provider bodies.

If only kNN fails, retrieval falls back to BM25. If Elasticsearch is unavailable, chat continues without retrieved memory. An uncertain embedding call retains its reservation and stops the request instead of silently retrying.

Unarchived messages expire after three days; archived messages persist but are excluded from prompts. Explicitly saved memories survive automatic source expiry. Explicit deletion or archiving removes derived memory, with ES cleanup delivered asynchronously. Account deletion removes application data while preserving aggregate site usage and content-free deletion tombstones until cleanup.

Completed provider-result caches are scrubbed after three days. Backup expiry and external-provider retention must be configured separately by the deployment operator.

## Usage controls

All paid paths—chat, profile generation, topic suggestions and embeddings—share atomic per-user and site-level reservations. Each user may have only one paid operation in flight. Chat is limited to ten admitted calls per minute.

The input estimate uses serialized UTF-8 bytes plus a margin, not an exact tokenizer. Reserve input plus maximum output, then settle the provider's actual total_tokens. Retrieved text is already part of input and is not counted twice. Actual usage above an estimate is still recorded.

TOKEN_LIMIT and SITE_TOKEN_LIMIT are lifetime aggregate token admission caps, not currency limits or the provider's remaining free quota. Chat and embeddings may have different prices and free allowances. Configure billing alerts and hard stops in the provider console separately.

Timeouts and incomplete streams retain reservations. Never automatically refund or retry an uncertain paid request. After checking provider billing and stopping the affected API/worker processes, an operator can reconcile a request:

```bash
cd api
../.venv/bin/python -m app.admin OPERATION_ID --actual-tokens 123 --evidence BILLING_REFERENCE --workers-stopped
```

This creates a reconciliation record, releases the reservation and keeps the original request non-replayable. It is a local operator command, not a public administrative API.

## Deployment notes

For public single-server Docker hosting, use the independent `compose.production.yaml` and follow [the deployment and acceptance guide](DEPLOYMENT.md). It includes HTTPS ingress, authenticated search, readiness checks and operational instructions. Do not expose the development Compose stack publicly. Container execution and real external services still require deployment-host verification.

Compose is an isolated local-development configuration, including disposable database credentials and an unauthenticated internal Elasticsearch instance. Production requires HTTPS, PostgreSQL migrations, a private AUTH_SECRET of at least 32 characters, SMTP with TLS and authenticated Elasticsearch; startup validates these prerequisites.

SSE must remain unbuffered and uncompressed through the reverse proxy. The Next proxy disables compression, and the API sends no-transform and X-Accel-Buffering headers. The synchronization service reads the durable event table roughly once per second per connection; Redis pub/sub fan-out is not implemented.

Authentication rate limits use the observed network peer. Shared proxies can therefore share a bucket; production ingress must normalize trusted client addresses and apply perimeter limits. Never trust arbitrary forwarded headers. Horizontal-load testing, observability, backup restore and independent security review remain deployment gates.

For an existing v0.1 database, back up first and verify its schema matches migration 0001 before stamping that baseline and upgrading. Never stamp an unknown schema. Fresh installations run `alembic upgrade head` directly.

Migration `0003` replaces the owner-only indexes on messages, calls, operations and events with composite indexes for ordered history, usage and event cursors. Both Compose stacks and the local launcher run this migration automatically. For a manual deployment, back up the database, stop writers, and run `alembic upgrade head` in `api` during a maintenance window. Index creation may block writes on existing tables.

## Verification

Run `python scripts/benchmark-algorithms.py` from the repository root with the API virtual environment active to compare local scan and indexed recall, or dense and sparse packing. It uses synthetic data, an in-memory database and ordered result checks. Timings exclude provider latency.

```bash
cd api
../.venv/bin/python -m pytest -q
cd ../web
npm run typecheck
npm run build
cd ..
bash tests/run-http-smoke.sh
# With the services running and Playwright/Chromium installed:
node tests/browser-smoke.cjs
```

See VERIFICATION.md for executed checks and unverified external dependencies. The identity review is a model-based check, not a guaranteed identity detector. Mock mode bypasses semantic profile review and must not be deployed publicly.

## References

- [Qwen embedding API](https://www.alibabacloud.com/help/en/model-studio/embedding)
- [Qwen OpenAI compatibility](https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope)
- [Elasticsearch dense_vector](https://www.elastic.co/docs/reference/elasticsearch/mapping-reference/dense-vector)


## Failure recovery

### Concurrency, deadlines and cancellation

`MAX_CONCURRENT_REQUESTS` (default 32) limits active HTTP requests per API process, including chat and sync streams until they close. Background sync connections can use at most 24 of the default 32 slots. The API reserves a quarter of the limit, rounded down with a minimum of one slot, for other traffic. With a limit of one, live sync is disabled. Excess requests receive 503 with `Retry-After: 1` before authentication, database work or paid admission. The Web client backs off when a sync connection is refused. `/v1/health` remains available. Multiply the process limit by the number of API processes when planning capacity. Existing database-backed per-user paid-operation limits still apply.

Qwen chat streaming uses asynchronous HTTP I/O. `STREAM_TIMEOUT_SECONDS` (default 120) bounds upstream stream generation; final database settlement is allowed to finish atomically. `PROVIDER_TIMEOUT_SECONDS` (default 45) configures chat network-operation timeouts. Prompt preparation is outside the stream deadline. Embeddings retain their existing 20-second network timeout. Synchronous database work is offloaded from the stream's event loop; non-streaming generation, retrieval and workers remain synchronous. Their running threads cannot be forcibly cancelled.

The chat **Stop generating** button aborts the browser request and preserves the draft. Stream disconnection or deadline expiry closes the upstream async response and marks unfinished calls uncertain, retaining the reservation for reconciliation. Cancellation cannot guarantee the provider stopped billing. Requests are never automatically replayed. Completed settlement remains authoritative even if the client disconnects before receiving it.

The normal pytest/CI suite includes a deterministic pressure test (4 occupied slots plus 200 concurrent overload requests), slot recovery after cancellation, and stream deadline/cancellation accounting checks. Run `cd api` then `../.venv/Scripts/python.exe -m pytest tests/test_concurrency.py -q` on Windows (`../.venv/bin/python` on Unix). These local tests use no paid services; they do not measure production PostgreSQL, proxy disconnect propagation or multi-replica throughput.

Provider connection establishment has at most two retries; read/write timeouts and interrupted generations are never automatically replayed. Authentication/access/model-not-found/rate-limit HTTP rejections (401/403/404/429) and failures before connection establishment release the application's reservation. Other provider failures remain uncertain, including 400 inspection errors and 5xx responses. Classification follows the [Model Studio error reference](https://www.alibabacloud.com/help/en/model-studio/error-code); application token reservations are not a provider billing statement.

Failed chat attempts remain recorded. The UI preserves the draft and uses a new request ID on a manual retry after a confirmed rejection. Failed metered operations can retry the same operation key; completed results remain cached. Uncertain operations require the existing operator reconciliation command and include a reference ID in errors. Historical uncertain records are not automatically refunded.

Search outages continue without retrieved memory and display an English warning during streamed chat. Keyword fallback remains available when only vector search fails. An uncertain paid embedding still stops the request.

Sanitized warning logs contain an event name, request/job reference and exception class, never exception text, provider bodies, credentials or chat content. Mail failures also return a reference. Memory synchronization retries with exponential backoff, logs attention on attempt five, and pauses after ten failed attempts without discarding the job. After repairing the service (and reconciling uncertain usage if needed), run `python -m app.worker retry-outbox --job-id JOB_ID` from `api`. This resumes only a paused job and preserves its original payload, including deleted-account tombstones. External log collection and alert delivery must still be configured by the operator.

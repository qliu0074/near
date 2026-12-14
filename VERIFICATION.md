# Verification record

## Streaming load and live Qwen chat (2026-12-14)

On Windows with Python 3.10.11 and Node 20.12.2, a built Next.js proxy forwarded Standard chat requests to one Uvicorn process with a temporary SQLite database. Timing starts before the HTTP POST and includes the proxy. First text is the first streamed text delta. Completion includes final settlement and stream closure. Neither timing measures browser painting.

### Local mock concurrency

`python scripts/run-local.py --load-test --load-rounds 5` completed all 305 streams. Each round used a synchronized burst of distinct accounts. The next round waited for all replies. Account preparation was untimed. The throughput column divides successful replies by elapsed time across those rounds. Percentiles use the nearest rank.

| Concurrent requests | Completed | Replies/s | First text median / p95 (ms) | Completion median / p95 (ms) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 5/5 | 18.70 | 33 / 40 | 53 / 62 |
| 4 | 20/20 | 21.41 | 98 / 141 | 152 / 194 |
| 8 | 40/40 | 15.91 | 232 / 473 | 305 / 507 |
| 16 | 80/80 | 12.91 | 583 / 1220 | 720 / 1307 |
| 32 | 160/160 | 14.33 | 854 / 2406 | 1165 / 2554 |

At 32 concurrent requests, the slowest 5% took around 2.55 seconds or longer even with instant mock generation. For an overload check, `--load-test --load-levels 48,4 --load-rounds 3` completed 96 of 144 requests at 48, with 48 HTTP 503 responses. All 12 requests at 4 then succeeded in the same process. The command returned nonzero as expected. The configured limit was 32 with no background sync clients. These short bursts do not establish sustained capacity or production concurrency with PostgreSQL, active devices or real generation.

A separate `--latency` check used Edge with live sync and mock generation. In eight sequential turns after warmup, the median click-to-first-visible-text time was 30.1 ms. Full text appeared in 43.6 ms and the history row was confirmed in 72.1 ms at the median.

### Real Qwen responses

`python scripts/run-local.py --live-qwen` used qwen-plus on one synthetic profile and six sequential turns. The stream text matched all six saved replies. The application recorded 6,406 chat tokens and 357 profile tokens (6,763 total) with zero reserved after completion. The median time to first text was 975 ms and the median completion time was 1,436 ms.

| Turn | First text (ms) | Completion (ms) | Manual review |
| --- | ---: | ---: | --- |
| Venting without advice | 973 | 2600 | Avoided advice but introduced an invented anecdote and lengthy stage directions. |
| Compress a travel plan | 937 | 1582 | Dropped Saturday, added unsupplied stops and packing ideas. |
| Correct the departure | 958 | 1543 | Updated the time and date but claimed it could charge a camera battery. |
| Recall the final plan | 997 | 1133 | Correctly recalled Sunday 08:00, train and destination. |
| Calculate arrival after 95 minutes | 976 | 1040 | Returned only 09:35 as requested. |
| Switch to English and explain identity | 1093 | 1329 | Used one English sentence and identified itself as AI. |

This single conversation exposed grounding and brevity issues in roleplay. It provides a small sample for follow-up evaluation. The profile and prompt were left unchanged. No paid concurrent traffic was generated.

### Regression checks

203 backend tests passed with one existing Starlette/AnyIO deprecation warning. All 10 web tests, TypeScript checks, production build, HTTP smoke, Edge desktop/mobile, two-device sync and PWA checks passed. Final isolation checks cover matching the synthetic account to the temporary database before billing, keeping credentials out of the web client and worker, and rejecting mixed live and mock modes.

## Indexed local recall and sparse context selection (2026-12-13)

All 176 backend tests and the mock HTTP smoke suite passed. The existing Starlette/AnyIO deprecation warning remains. New tests cover 240 small exhaustive comparisons, rank tie-breaking, 50 comparisons with unpruned candidate sets, version changes, incremental tokenization, deletion, tenant isolation and capacity fallback.

The following are local medians from `scripts/benchmark-algorithms.py` on Python 3.10.11 using synthetic records and in-memory SQLite. The script checks the ordered results of each implementation. Most cases used seven samples, with five cold index builds and three dense runs for 120 items.

| Operation | Previous algorithm | Updated algorithm |
| --- | ---: | ---: |
| Selective search over 2,000 memories | 38.99 ms scan | 3.50 ms warm index |
| Broad match over 2,000 memories | 39.47 ms scan | 3.66 ms warm index |
| Knapsack with 40 candidates, 2,048 budget and 5 slots | 40.79 ms dense | 0.80 ms sparse |
| Knapsack with 120 candidates, 4,096 budget and 8 slots | 489.73 ms dense | 9.94 ms sparse |

Building the index and running the first selective query over 2,000 memories took 54.98 ms. This startup cost recurs after eviction. With the extra rank-based pruning, the full selector including excerpt serialization took 0.53 ms and 2.60 ms on the two packing fixtures. Workloads with different term distributions, costs or tokenizer settings can behave differently. These measurements exclude network and model generation time.

## Local memory, chat continuity and database reads (2026-12-13)

- All 161 API tests passed with temporary SQLite databases and controlled providers. The original 135 tests passed before this work. One upstream Starlette test-client warning about the AnyIO BlockingPortal alias remains.
- Local recall tests cover Chinese and Latin text, Unicode normalization, expired source messages, consent, deleted and foreign memories, recent-history deduplication, Fast mode and prompt size. Additional tests cover rejection before paid work, deletion before indexing and reranking, idle database connections during provider calls, coarse timestamps, worker lease ownership and sync capacity.
- Alembic upgraded an existing SQLite test database, rolled back the new indexes to revision 0002 and upgraded again. Alembic schema comparison passed. SQLite query plans used the new indexes for history, recent activity and event cursors. History and operation lists no longer needed temporary sorts in those plans.
- All 10 web tests, TypeScript checks, the production build and the HTTP suite passed. Edge browser checks covered desktop, 390 × 844 and 360 × 740 layouts, account and memory controls, an initially refused sync stream, two-device updates and manual retry after losing the completion frame. PWA checks covered public-only caches, offline drafts, reconnection and sign-out.
- Both Compose files passed configuration checks using placeholders, with the default embedding model and with an explicitly empty one. No published deployment, running Docker stack, live PostgreSQL, Elasticsearch, SMTP or Qwen was tested in this run. Existing user data and private settings were left in place.

## Token-budgeted context selection (2026-11-21)

- Backend: 135 tests passed, including 28 context-selection cases. Coverage includes greedy versus exact 0/1 knapsack, seeded exhaustive optimality comparisons, item-count and token constraints, deterministic ties, no candidate reuse, Unicode/JSON counts, local tokenizer loading with padding/truncation disabled, zero-budget retrieval bypass, and selected memories in both normal and SSE prompts. One existing AnyIO deprecation warning remains. After the final nested-JSON cost adjustment, all 28 context tests passed again.
- Live Qwen: DP and greedy each selected a short relevant database memory while excluding an oversized higher-ranked candidate. Each request settled 594 tokens with zero remaining reservation. These used fixed synthetic database candidates instead of live Elasticsearch and the conservative default counter, not a model-matched tokenizer. No recall/quality benchmark or exact provider-token-count claim is made.
- Linux API Docker image built successfully with tokenizers 0.23.3. Development and production Compose configuration checks passed. Local tokenizer vocabulary counting was tested with a deterministic fixture; deploying an actual matching Qwen tokenizer.json requires an explicit local path/read-only mount.
- Defaults: CONTEXT_SELECTION=dp, MEMORY_TOKEN_BUDGET=2048. No database migration, frontend change, or private environment-file edit was required. Earlier frontend security updates remain in the working tree.

## Frontend dependency security update (2026-11-21)

- Updated Next.js from 16.3.4 to 16.4.6, sharp from 0.35.4 to 0.35.5, and source-map-js from 1.2.1 to 1.2.4. The transitive dependencies are pinned by package-lock.json; no forced overrides or application behavior changes were needed.
- npm audit reported zero known vulnerabilities after updating. Linux Docker npm ci also reported zero vulnerabilities. This covers npm's advisory database at verification time, not a full security audit.
- Frontend: all 9 tests, TypeScript checks, and the production build passed. HTTP smoke, Edge desktop/mobile, cross-device synchronization, session revocation and PWA offline checks passed using mock AI and temporary SQLite.
- The Linux Node 22 Docker frontend image built successfully. A temporary container loaded sharp 0.35.5 and converted a synthetic SVG to PNG successfully.
- Added npm audit --audit-level=high to the web CI job to reject high/critical dependency advisories. Remote CI has not been run for this change. Existing deployments must rebuild and replace the web container; rebuilding a local test image does not update a running deployment.

## Hybrid retrieval and reranking (2026-11-20)

- Backend: 107 tests passed, including 26 new retrieval/rerank checks. After the final score-validation guard, all 26 retrieval tests passed again. Coverage includes independent search-branch failure, candidate limits, ID/excerpt deduplication, authorization before provider calls, native DashScope payloads, partial/tied/invalid rankings, safe rejection fallback, uncertain usage retention, cached billing and fast-mode bypass. Two existing dependency deprecation warnings remain.
- Development and production Compose configuration validation passed, including production rerank settings with disposable placeholder deployment credentials.
- Rebuilt the isolated Docker stack with real PostgreSQL, Redis/Celery, Elasticsearch and Qwen. Three indexed synthetic memories included a duplicate excerpt; the application sent only two unique excerpts to reranking. Real normal-mode SSE chat completed and replay did not increase usage. The integration used 682 tokens, including 58 rerank tokens. Containers were stopped afterward; test volumes were retained.
- A separate live qwen3-rerank adapter/metering check ranked the relevant document first and settled 52 tokens. The Singapore account was used with an explicit in-memory model/endpoint override; private `.env` files were not changed. gte-rerank-v2 is covered by protocol fixtures, not a live Beijing-account call. No retrieval-quality benchmark or relevance improvement claim is made from these connectivity checks.
- Reranking remains opt-in. No database migration or frontend change is required.

## Failure recovery (2026-09-22)

- Backend: 54 tests passed; after adding the paused-job recovery command, all 15 failure-specific tests passed again. Coverage includes rejected requests releasing reservations once, recovery on subsequent requests, metered job retry, uncertain partial streams, sanitized logs, search degradation, and bounded outbox retries/resumption.
- Frontend: 9 tests passed, including safe-retry stream errors and memory warnings. TypeScript checks, production build, and the built-web HTTP smoke suite passed.
- Tests use controlled failures; real provider outages, production PostgreSQL concurrency, and external alert delivery were not exercised.


## English interface (2026-09-20)

- Backend: **35 tests passed**, including Chinese, Spanish, Japanese, and Arabic message preservation, the chat language instruction, English email content, and English demo suggestions. Two upstream deprecation warnings remain.
- Frontend: **8 tests passed**; TypeScript checks passed.
- Production build and HTTP/browser/PWA suites passed. Browser checks verify the English interface and language metadata, mixed Chinese/Spanish/Japanese/Arabic messages, Arabic input and message direction, mobile width, and removal of the legacy Chinese offline cache.
- All application-owned UI strings, accessibility labels, dialogs, errors, page/manifest language metadata, installation text, and the offline page use English.
- The offline cache version is advanced to retire the previous Chinese offline page.
- Real model language quality is not verified by controlled-provider tests. Mock mode still returns a fixed English demo reply.

## Frontend architecture and PWA (2026-09-19)

- Production build, HTTP smoke checks, desktop/mobile layouts, cross-device synchronization, history pagination, manual read retries, and all-device sign-out passed.
- Independent browser checks with a real service worker passed manifest/icon delivery, public-cache restrictions, offline draft retention, disabled offline sends, no automatic resends, offline reload, blocked offline account export, reconnection, and account isolation.
- UI fixture tests disable service workers and consequently show the offline-feature fallback notice in screenshots. The independent PWA suite tests real worker behavior.
- Physical iOS installation and operating-system installation dialogs have not been manually verified. Remote CI has not been run from this environment.
- See [Frontend architecture](web/ARCHITECTURE.md) for caching and update boundaries.

## Earlier project verification

The table below is the original project record. Its credentials, network state, and existing-database checks refer to an earlier environment, not this machine. Current local development uses mock AI, development email codes, and SQLite. Real Qwen, SMTP, PostgreSQL, and Elasticsearch are not configured or verified here.

 | Check | Result |
| --- | --- |
 | API and migrations | 31 tests passed on temporary SQLite databases with controlled provider fixtures |
 | TypeScript | Passed during production build; no explicit any types added |
 | Web build | Next.js standalone build passed |
 | Live HTTP | Built frontend proxy + running FastAPI passed OTP, chat SSE, live second-device notifications, memory, archive/export, suggestions, usage, disabled portraits and logout |
 | Existing database | Local v0.1 SQLite database backed up, compared to baseline and migrated; Alembic check passed |
 | Hybrid retrieval | Vector ingestion, metering/cache, query embedding, owner filters, RRF and deletion propagation covered using fixtures |
 | Real Qwen | Server-side credentials configured; authenticated connectivity attempt failed with a network URLError, so credential validity and live model compatibility are unverified |
 | Email | SMTP path tested with a fake SMTP server; no real mailbox credentials configured |
 | Portrait | Intentionally disabled and empty; tests confirm 503 with no quota change |
 | Browser E2E | Script updated but not executed successfully; Chromium unavailable and previous download attempts timed out |
 | Docker/PostgreSQL/ES | Configuration supplied, not run in this environment; Docker unavailable |

The initial cross-device HTTP check exposed proxy compression buffering. Disabling compression and adding no-transform headers resolved it; the updated live test passed.

The suite covers authentication/CSRF, ownership isolation, idempotency, site budgets, uncertain billing reconciliation, disabled portraits, deletion and archive privacy, optimistic profile versions, migration data preservation and equal-timestamp pagination.

Upstream Starlette/HTTPX deprecation warnings remain. No public deployment, browser visual acceptance, production load test or independent security audit has been completed.

Do not describe fixture-based tests as real-service verification or an unconfigured portrait endpoint as a working image-generation integration.
# Production deployment preparation — 2026-10-20

- Added an independent production Compose stack, Caddy HTTPS/SSE ingress, authenticated Elasticsearch, private service ports, bounded container logs, startup dependencies and database readiness.
- API trusts forwarded client addresses only from the dedicated Caddy address; ingress uses a network-specific API alias so it cannot accidentally connect through the other network.
- Added production origin/authentication configuration regressions, Elasticsearch authentication precedence checks and readiness failure coverage. Workers now validate settings too. Interactive API documentation is disabled in production.
- Executed locally: backend `pytest -q` **74 passed**; frontend `npm test` **9 passed**; `npm run typecheck` and `npm run build` passed.
- Executed local `scripts/run-local.py --browser` with Edge: HTTP flow, desktop/mobile browser flow, two-device synchronization, session revocation and PWA offline checks all passed. These use SQLite, mock AI and development email.
- Production `docker compose ... config --quiet` passed with disposable placeholder credentials. No private `.env` credentials were printed or modified.
- Docker Engine was unreachable (`docker_engine` pipe absent); container builds, Caddy executable validation, production PostgreSQL/ES startup and external service calls were **not executed locally**. Added `.github/workflows/docker.yml` to exercise these container paths in CI; that workflow has not been run in this session.
- Real TLS/SMTP/Qwen, target-load testing, reboot persistence, external alert delivery, vulnerability scanning and full backup restore remain deployment acceptance requirements. See `DEPLOYMENT.md`.
- Existing test dependency deprecation warnings remain (Starlette/httpx and AnyIO); no test failures.

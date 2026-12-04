# DGMarket AI

DGMarket AI is a chat-style web app that turns a tender notice into DGMarket's complete, schema-validated **72-field JSON record**.

You paste a notice page (HTML or page text), or attach a scraper JSON file, and say *"extract this tender"*. The assistant works out the five scraper inputs (`notice_text`, `notice_url`, `attachments`, `script_name`, `crawled_at`). It asks only when an essential input is missing, then streams back the validated record.

```
Browser (React 19 + Vite, TypeScript) ──/api/* proxy──► FastAPI (Python 3.12) ──► tender_extractor engine (read-only)
  chat UI, SSE reader                               chat + extraction       └► AI provider (keys stay on the server)
                                                    SQLite: chats, results,       ├ Anthropic SDK → Claude (default)
                                                    usage                         └ LiteLLM → Gemini · OpenRouter ·
                                                                                    Anthropic · Ollama · LiteLLM Gateway
```

## How a record is produced

1. **Engine rules first.** The existing `tender_extractor` engine runs unchanged: per-source rules, attachment parsing (IREPS NIT PDF, Mahatenders BOQ) and business rules. This step is deterministic and costs nothing.
2. **Attachments.** Every other attachment is downloaded and read, using OCR when it is scanned. Its text is added to `notice_text` (the client rule), and key fields the page lacks are filled from it. See [Operational challenges](#operational-challenges-and-how-the-app-handles-them).
3. **AI gap-filling and translation.** This runs on Claude or on any LiteLLM model (see [AI providers](#ai-providers)), through the engine's own AI hook, with the same 11 fields and the same evidence check. It adds:
   - English titles and summaries for non-English notices;
   - a second gap-fill pass for France and TED, the sources where the rules miss the most fields;
   - English translations of lot titles and descriptions.
4. **CPV classification.** Some sources publish no CPV codes; the engine flags these as `cpv_needs_classification` or `cpv_category_unmapped`. For them, the model picks codes, and every code must exist in the EU CPV 2008 master list in `backend/data/cpv_codes.csv` (9,454 codes).
5. **Evidence check.** Any AI value that the notice text and attachments do not support is rejected, and the record goes to review.
6. **Translation QA and validation.** Translations pass the quality gates. Then the engine's `finalise()` and `validate_record()` run against the client's `schema.json`, with one repair attempt if needed. The result is **valid** or **review**, and review results list their reasons.

With the attachment step switched off (`DG_DOCUMENTS=0`, or `process(..., documents=False)`), rules-only output is **byte-identical** to the engine's own `process_record`. This was checked on all 630 gold records: 630 of 630 identical, 629 schema-valid. The parity test covers it.

## Modes

| Mode | When | What happens |
|---|---|---|
| `claude` | `LLM_PROVIDER=anthropic` (default) and `ANTHROPIC_API_KEY` set (or an `ant auth login` profile) | Full pipeline on Claude through the Anthropic SDK; the conversation is also handled by Claude, with tool calls |
| `litellm` | `LLM_PROVIDER=litellm` and at least one configured LiteLLM model is usable | Full pipeline on the configured model, with ordered fallbacks; the conversation uses a tool-calling LiteLLM model |
| `rules` | no usable credentials (default fallback) | Engine only. A built-in assistant handles the chat, and the UI shows a **Rules-only** banner |
| `mock` | `AI_MODE=mock` | Demo: the AI code paths run with a mock model that fills nothing. Every record is marked for review (`demo_mode_no_real_ai`), so demo output is never presented as valid |

`AI_MODE=auto` is the default. It uses the provider named in `LLM_PROVIDER` when its credentials work, and `rules` otherwise. The sidebar footer shows the active provider, model, fallbacks and the AI spend so far.

## AI providers

The provider is chosen with environment variables in `backend/.env`. The rest of the pipeline is identical whichever provider runs: the extraction schema, the engine's evidence check, the CPV master-list check, client-schema validation, the valid/review status and the JSON output.

### Anthropic SDK (default)

`LLM_PROVIDER=anthropic` uses the official `anthropic` SDK. Model choice is `DG_MODEL` (default `claude-opus-5-5`) and `DG_CHAT_MODEL`, with effort set by `DG_EFFORT` / `DG_CHAT_EFFORT`. You get structured outputs, prompt caching and server-side refusal fallback. This path does not import LiteLLM at all.

### LiteLLM provider layer

`LLM_PROVIDER=litellm` routes every AI call through [LiteLLM](https://docs.litellm.ai/) (`backend/app/llm/litellm_client.py`). Models are named with LiteLLM provider prefixes:

| Provider | `LITELLM_MODEL` example | Credentials |
|---|---|---|
| Google Gemini | `gemini/gemini-2.5-flash` | `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) |
| OpenRouter | `openrouter/google/gemini-2.5-flash`, `openrouter/anthropic/claude-sonnet-4.5` | `OPENROUTER_API_KEY` |
| Anthropic Claude | `anthropic/claude-sonnet-5-5` | `ANTHROPIC_API_KEY` |
| Ollama (local) | `ollama_chat/qwen2.5:7b` | a running Ollama at `OLLAMA_API_BASE` (default `http://localhost:11434`) with the model pulled |
| LiteLLM Gateway | `litellm_proxy/dgmarket-default` | `LITELLM_PROXY_API_BASE` + `LITELLM_PROXY_API_KEY` (master or virtual key) |

Example: Gemini first, then OpenRouter, then a local model.

```ini
LLM_PROVIDER=litellm
LITELLM_MODEL=gemini/gemini-2.5-flash
LITELLM_FALLBACK_MODELS=openrouter/google/gemini-2.5-flash,ollama_chat/qwen2.5:7b
GEMINI_API_KEY=...
OPENROUTER_API_KEY=...
```

| Variable | Default | Meaning |
|---|---|---|
| `LITELLM_MODEL` | — | primary model for extraction and chat |
| `LITELLM_FALLBACK_MODELS` | — | comma-separated, tried in order |
| `LITELLM_CHAT_MODEL` | primary | separate conversation model (needs tool calling) |
| `LITELLM_JSON_MODE` | `auto` | `json_schema` = constrained output; `json_object` = JSON with the schema in the prompt |
| `LITELLM_TIMEOUT` / `LITELLM_NUM_RETRIES` / `LITELLM_MAX_TOKENS` | 120 s / 2 / 8192 | per request |
| `LITELLM_REASONING_EFFORT` | — | optional, dropped for models that do not support it |

**At startup**, each configured model's readiness is checked: credentials present, gateway URL and key set, or Ollama reachable with the model pulled. Unusable models are skipped, and each one's reason is shown in `GET /api/health → llm_models`. Restart the backend after changing keys or starting Ollama.

**Fallbacks and error handling.**

- LiteLLM retries transient errors within a model (`LITELLM_NUM_RETRIES`).
- Any error that survives the retries moves on to the next model. That covers authentication, quota or rate limits, outages, a context window that's too small, content refusal, and invalid or cut-off JSON.
- If a provider rejects the JSON schema itself, the same model is retried once in `json_object` mode.
- If every model fails, the record is still produced by the engine, with status **review** and reason `llm_unavailable`. That reason lists each model's failure, with credentials scrubbed.
- The result card shows which model answered, the number of failed attempts, tokens, and cost. Cost is "unknown" when LiteLLM has no price, such as for gateway aliases. Local Ollama models cost $0.

**Chat.** The conversation uses OpenAI-style tool calling through LiteLLM with the same tools as the Claude loop, and its replies stream. Models without tool calling are skipped. If no chat model works, the built-in assistant answers and extraction still runs on LiteLLM.

**Gateway.** `gateway/config.example.yaml` maps DGMarket aliases to providers. Run it with `litellm --config gateway/config.yaml --port 4000` (after `pip install "litellm[proxy]"`), or with `docker compose --profile gateway up`. Then use `litellm_proxy/<alias>` model names.

## Operational challenges and how the app handles them

| # | Challenge | What the app does | Measured on real data (Nov 2026) |
|---|---|---|---|
| 1 | Critical details are buried in PDFs, scans and images | Every attachment is downloaded and read:<br>• PDF text layer (PDFium);<br>• local OCR (RapidOCR PP-OCRv5) for pages without one, images, DOCX, XLSX/XLS, ZIP (with zip-bomb limits).<br>Then the estimated value, bid security/EMD, document fee, submission deadline, pre-bid date and eligibility are extracted:<br>• rules first: keywords in EN/FR/DE/ES/PL/CS/HR/RO, the engine's date and amount parsers, Indian lakh/crore amounts;<br>• then the AI pass, in AI modes.<br>Every value keeps its evidence snippet. Fields only fill gaps, and get **DOC** markers | • Scanned IREPS correction slips were read with OCR (9 documents in 24 notices).<br>• A scanned French test notice gave the amount, bid security, deadline and eligibility exactly.<br>• 0 wrong values on 24 real IREPS/Mahatenders notices, after excluding generic rulebooks (conditions, GFR) and rule-table thresholds |
| 2 | Inaccurate translations | Quality gates send a translation to review when:<br>• it is not English;<br>• it lost a number of 3+ digits (amounts, years, references);<br>• it is much shorter than the original;<br>• it is a copy of the original.<br>The prompts carry a procurement glossary (FR/DE/ES/PL/CS/IN) and demand complete translations. Notices declared EN but written in another language get a note | Language detection false positives on gold: 3 in 621 (all-caps text). Lower-casing fixes most, and this check is info-only |
| 3 | Missing tenders | **Coverage check** against the official feeds, the **TED Search API** and the **Find a Tender OCDS API** (keyless). It gives the exact list of missed notices with official URLs, a CSV export, and optional manual-queue tasks | Find a Tender awards on 26 Jan 2026: **296 official, 289 scraped, 8 missed** (97.3%); 5 of the 8 are award *updates*. TED on 27 Jan: 3,511 notices published |
| 4 | CAPTCHA | **Not bypassed.**<br>• CAPTCHA, JavaScript bot challenges (AWS WAF, Cloudflare) and firewall pages are detected, including "PDF" links that serve a CAPTCHA page; those are removed from the cache.<br>• Blocked critical documents go to the **manual queue**: the operator opens the URL in a browser, completes the check, and pastes or uploads the file in the chat.<br>• Official feeds avoid CAPTCHAs entirely where they exist | Marchés Online: Cloudflare challenge (the client sheet says CAPTCHA: Yes). TED portal: AWS WAF challenge. The TED API and Find a Tender API are open |
| 5 | VPN / geo-restricted portals | `DG_SOURCE_PROXIES` routes the hosts you choose through **your own** in-country proxy or VPN gateway (downloads and health checks). The **source health check** reports geo-blocks, timeouts, challenges and latency per portal | All seven checks report their status from this machine (see the Operations page) |
| 6 | Missing attachments | • Attachments come from the scraper and from document links in the page.<br>• Each source is checked against what it should provide (IREPS → NIT, Mahatenders tender notice → BOQ ZIP).<br>• Corrigenda are detected, and a changed deadline goes to review.<br>• Archived files (S3 `InvalidObjectState`) are reported as "restore first", not as missing.<br>• Critical problems go to the manual queue | Mahatenders attachments on documentsnetwork.info are in **S3 archive storage**: they exist but must be restored before they can be read |
| 7 | Slow scraping | • Per-host pacing replaces the engine fetcher's global lock (different portals download in parallel).<br>• Parallel attachment downloads.<br>• An extracted-text cache by file hash: standard documents repeat across thousands of notices.<br>• Page and OCR budgets for non-critical documents.<br>• Per-stage timings per record, and records per minute per batch.<br>• Official feeds instead of page scraping | One IREPS notice with 21 attachments: 38 s → **19 s** on the first run and **3.3 s** on repeats (the documents step went from 15.7 s to 0.06 s through the text cache) |

**Operations page** (`/ops`, linked in the sidebar) has three panels:
- source health;
- coverage check: upload a scraper file, pick the source and dates, get the missed notices and a CSV;
- manual queue: open, resolve or dismiss items, with a note.

**API**: `GET /api/sources/health`, `POST /api/coverage`, `GET /api/coverage/{id}/missing.csv`, `GET /api/manual-queue[?status=open|resolved|dismissed|all]`, `PATCH /api/manual-queue/{id}`.

**CLI** (for the scraper team):

```powershell
.venv\Scripts\python scripts\check_sources.py
.venv\Scripts\python scripts\coverage.py --family gb_findtenserv --from 2026-01-26 --to 2026-01-26 --scraped path\gb_findtenserv_ca.json --kinds ca --csv missing.csv
```

**Limits.**
- Scrapers aren't part of this project, so challenges 3, 4, 5 and 7 are handled around them: detection, official feeds, proxies, the manual queue and faster post-processing.
- The official feeds exist only for TED and Find a Tender. Marchés Online, IREPS and Mahatenders publish no open feed.
- Legacy `.doc` and `.rar` files aren't read; they are reported as unsupported.
- OCR models download once (~20 MB per script) the first time they're used.

## Frontend stack

- **React 19 + Vite 8**, TypeScript, Tailwind CSS v4 (`@tailwindcss/vite`), self-hosted Geist fonts.
- Single-page app with two routes: `/` (chat) and `/ops` (operations). A minimal History-API router lives in `lib/navigation.ts` and `lib/router.tsx`.
- Code layout: `src/` (entry, app shell, styles), `components/` (UI), `lib/` (API client, SSE parser, types, helpers), `tests/` (Vitest + Testing Library).
- Scripts:
  - `npm run dev`: dev server with hot reload;
  - `npm run build`: type-check, then build `dist/`;
  - `npm start`: serve the build;
  - `npm test`, `npm run lint`, `npm run typecheck`.
- Production (Docker): the build is served by nginx, which also proxies `/api` with buffering off so streamed replies arrive live.

## Setup (Windows, local)

You need Python 3.12, Node 20 or later, and the **DG Market Extraction** project next to this folder. That project is read, never written.

```powershell
# backend
cd backend
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
copy .env.example .env          # then configure Claude or a LiteLLM provider in backend\.env (optional)
.venv\Scripts\python scripts\fetch_cpv.py     # only if data\cpv_codes.csv is missing
.venv\Scripts\python -m uvicorn app.main:app --port 8000

# frontend (second terminal)
cd frontend
npm install
copy .env.example .env.local
npm run dev                     # Vite dev server with hot reload, http://localhost:8080
# or production build: npm run build && npm start   (serves dist/ on http://localhost:8080)
```

The backend finds the engine through `DG_ENGINE_PATH` in `backend/.env`, which defaults to `C:\Users\hamza\OneDrive\Desktop\DG Market Extraction`. It imports the engine's `src` folder directly, so nothing is installed into the engine folder. All writes go to `backend/var/`: SQLite, uploads, results, attachment downloads and the AI response cache.

### Docker

```powershell
copy .env.example .env                  # set ENGINE_HOST_PATH if the engine is elsewhere
copy backend\.env.example backend\.env  # add ANTHROPIC_API_KEY or LiteLLM provider settings
docker compose up --build               # http://localhost:8080
docker compose --profile gateway up --build   # also start a LiteLLM Gateway (needs gateway\config.yaml)
```

The engine folder is mounted **read-only** at `/engine`, and app data lives in the `dgai-data` volume. The Docker files have not been tested yet, because Docker wasn't available on the development machine.

## Using it

- **Paste a notice page** (HTML or page text) and include the notice URL in the same message. Example: `Extract this tender https://ted.europa.eu/en/notice/-/detail/00057566-2026` followed by the page HTML.
  - The source and notice type (`spn` / `ca` / `amd`) are detected from the URL and the page layout. Measured on the 630 gold pages: 622 correct, 1 asked, 7 wrong.
  - When the type is inferred, the reply says so, so you can correct it.
- **Attach a scraper JSON** with the paperclip or by drag-and-drop:
  - a file with one record is extracted directly;
  - a file with many records is processed as a **batch**, with live progress, re-crawled duplicates removed, and a zip of `valid/` and `review/` files in the engine's naming (`<script_name>_<timestamp>.json`) plus a `summary.json`;
  - JSON Lines (`.jsonl`), wrapper objects (`{"data": [...]}`, `records`, `items`, `results`, `notices`, `tenders`, `rows`) and common alternative key names all work: `html`, `content` or `body` count as `notice_text`; `url` or `link` count as `notice_url`; `script` or `spider` count as `script_name`; `scraped_at` or `timestamp` count as `crawled_at`. Key matching ignores case and `_`.
- **Attach a notice file**, of any of these kinds:
  - **Text or HTML.** `.html`, `.htm`, `.txt`, `.xml`, or a file with no extension such as `notice_text`. An uploaded text file is always treated as the notice, even a short one.
  - **Document.** PDF, Word (`.docx`), Excel (`.xlsx`) or an image (`.png`, `.jpg`, `.tif`). The text is read, using OCR for scanned pages, and becomes `notice_text`. The file is kept as the notice's own document, so key fields such as the deadline and the value are also read from it.
  - **ZIP archive.** The app looks inside in this order:
    1. scraper JSON, which runs as a batch;
    2. otherwise an HTML or TXT notice page, and the other files are processed as its attachments;
    3. otherwise the notice document itself, chosen by a name like `NIT`, `notice`, `avis` or `tender`, then PDF before other files, then size. The other files are its attachments.
  - **Limits.** A ZIP may hold at most 200 files and 200 MB unpacked. `__MACOSX` entries are ignored.
  - A PDF or ZIP carries no notice URL, so include it in the message (`extract this tender https://...`), or the assistant asks for it.
- **State any input yourself.** Values you give always win over what the app detects. There are three ways:
  - **Type them in the message**, one per line or several on one line:

    ```text
    notice_url: https://ireps.gov.in/...
    script_name: in_ireps_spn
    crawled_at: 30/01/2026 10:30
    attachments: https://.../nit.pdf, https://.../boq.pdf
    notice_text: <paste the notice HTML or text here>
    ```

    Everything after `notice_text:` is the notice, however short. Labels placed after the notice are still read.
  - **Attach input files** in the same message. Name each file after its input: `notice_text`, `notice_url`, `script_name` and `crawled_at` (with or without `.txt`), and `attachments.json`. Each file holds just the value. The `notice_text` file is the notice, and the other files supply its inputs.
  - **Put the same files in a ZIP**, which becomes one complete scraper record. Other PDFs in the ZIP become the notice's attachments.

  How values are read:
  - **`crawled_at`** accepts ISO 8601 (`2026-01-30T10:30:00Z`), `2026-01-30 10:30`, day-first dates (`30/01/2026 10:30`, `30-01-2026`), `30 Jan 2026` or epoch seconds. It is stored as ISO 8601 with a time zone; UTC is used when none is given.
  - **`script_name`** must be one of the known sources. `source: mahatenders award` also works.
  - **`attachments`** takes a JSON list of scraper attachment objects or plain URLs.
  - **Invalid values** are not used, and the reply says why. An invalid input file is rejected at upload with the reason.
  - **Batches:** in a scraper file with several records, a typed `script_name` or `crawled_at` only fills records that lack one. A typed `notice_url` or `attachments` is not applied, because each record has its own.
- **Missing inputs.** If `script_name` or `notice_url` is missing, the assistant asks in one short question. `notice_url` is required by the DGMarket schema and is also used to download attachments. Source options appear as chips you can click.
- **Result card.** It shows:
  - a Valid or Needs review badge and the number of fields;
  - tabs for the syntax-highlighted, collapsible **JSON**, a **Fields** table and **Review** reasons;
  - **AI** markers on AI-filled fields;
  - **Copy JSON** and **Download JSON**, which give the complete engine output including `_review` for review records;
  - token and cost usage.
- The sidebar has New chat, history grouped by date, and rename and delete.

## API (FastAPI, `http://localhost:8000/docs`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | mode, provider, active model and fallbacks, readiness of each LiteLLM model, schema field count, known script names |
| GET/POST/PATCH/DELETE | `/api/chats`, `/api/chats/{id}` | chat history |
| POST | `/api/chats/{id}/messages` | send `{text, upload_ids}` and get a **server-sent event stream** of `token`, `stage`, `notice`, `result`, `batch`, `question`, `error` and `done` events |
| POST | `/api/uploads` | upload a notice or scraper file: HTML, TXT, XML, JSON, JSONL, PDF, DOCX, XLSX, image or ZIP (25 MB limit by default) and get the detection summary |
| POST | `/api/extract` | direct use: send the five inputs as JSON and get the validated record and status back |
| GET | `/api/results/{id}`, `/api/results/{id}/download` | a result and its full JSON |
| POST/GET | `/api/batches`, `/api/batches/{id}`, `/api/batches/{id}/download` | batch runs and their zips |
| GET | `/api/usage[?chat_id=]` | tokens and cost, for extraction and chat |

## Security

- Provider keys exist only in `backend/.env`: Anthropic, Gemini, OpenRouter and the LiteLLM Gateway key. That file is git-ignored. Keys are never sent to the browser. Provider error messages are scrubbed of anything that looks like a key before they are logged or shown. `/api/health` reports model names and readiness only.
- The browser only talks to the frontend origin. `/api` is proxied to the backend by the Vite dev/preview server locally (`vite.config.ts`) and by nginx in Docker (`frontend/nginx.conf.template`). Both add `APP_ACCESS_TOKEN` on the server side; `BACKEND_URL` and the token have no `VITE_` prefix, so they are never bundled into browser code.
- Set `APP_ACCESS_TOKEN` in both `.env` files to require a bearer token on every backend API call. `/api/health` stays public.
- CORS is limited to the frontend origin.
- Uploads are checked for type and size.
- All model tool inputs are validated, and a chat can only use its own uploads and results.
- AI spend is capped per batch (`MAX_COST_PER_BATCH`, default $5) for both providers. Prices LiteLLM doesn't know aren't counted toward the cap.

## Cost

- **Claude Opus 5.5** is $4 / $20 per million input / output tokens. Prompts are capped at about 60K characters of notice text, so a record that needs AI typically costs **$0.05–0.10** on Opus.
- **LiteLLM models** are priced from LiteLLM's model map.
- **Local Ollama** models cost $0.
- **Gateway aliases** show "cost unknown"; use the gateway's own spend tracking for those.
- English records with no gaps make no extraction call at all.
- Identical requests are answered from the disk cache for free, on both providers. Prompt caching is on for the Anthropic SDK path.

## Tests

```powershell
cd backend;  .venv\Scripts\python -m pytest              # 71 tests: unit, API, documents/OCR, coverage logic, sampled parity (~2 min)
$env:DG_FULL_PARITY=1; .venv\Scripts\python -m pytest tests/parity   # all 630 gold records (~15 min)
cd frontend; npm test; npm run lint; npm run build
```

The default backend run makes no paid model calls. The tests come in three tiers:

| Tier | Folder | What it proves | How it runs |
|---|---|---|---|
| Documents, OCR, blocking | `tests/unit/test_documents.py`, `tests/unit/test_blocking_and_fetcher.py`, `tests/integration/test_documents_pipeline.py` | Real OCR on generated scanned PDFs and images (FR, EN/IN); DOCX/XLSX/ZIP; real HTTP to a local server serving PDFs, CAPTCHA pages, 403, 429 and AWS-WAF challenges; the full pipeline filling a missing value from a scanned attachment and queueing a blocked one | always |
| Coverage | `tests/integration/test_coverage.py` | Reconciliation logic; with network, the real Find a Tender and TED feeds against the gold scrapes | logic always; feeds with `DG_NETWORK_TESTS=1` |
| Logic | `tests/unit`, `tests/api` | This project's code paths: request shape, fallback order, JSON handling, tool loops, evidence rejection, CPV checks, usage, SSE. Fake clients drive the branches, so these are **not** proof that a provider works | always |
| Real endpoints | `tests/integration` | Real LiteLLM transports against real failing endpoints, with nothing faked: Ollama and Gateway on closed ports, the fallback chain, and the full pipeline producing an honest `llm_unavailable` record | always (local) |
| | | Real Gemini, OpenRouter and Anthropic error responses for invalid keys | `DG_NETWORK_TESTS=1` |
| | | Routing and error mapping through a running LiteLLM Gateway | `LITELLM_TEST_GATEWAY_URL` + `LITELLM_TEST_GATEWAY_KEY` (+ optional `LITELLM_TEST_GATEWAY_FAILING_ALIAS`) |
| **Live** | `tests/live` | Real successful calls per provider: structured JSON, the full pipeline with CPV master-list and schema checks, translation of a non-English notice, and the native Claude SDK | `DG_LIVE_TESTS=1`, plus that provider's credentials (see the file's header); each provider skips with its reason when credentials are missing |

```powershell
$env:DG_LIVE_TESTS=1; $env:GEMINI_API_KEY="..."; .venv\Scripts\python -m pytest tests/live -rs
```

**Verification status of the LiteLLM layer, as of this change:**

- **Verified with real calls:**
  - real Gemini, OpenRouter and Anthropic endpoints return authentication errors for invalid keys, and these map to `auth`;
  - real Ollama and Gateway connection failures map to `unreachable`;
  - the ordered fallback chain runs across all five providers;
  - a real **LiteLLM Gateway 1.111** run locally routed requests and relayed upstream errors;
  - the full app ran with `LLM_PROVIDER=litellm` through that gateway: chat fell back to the next model and then to the built-in assistant, and extraction produced a 72-field review record.
- **Not yet verified:** a *successful* model answer from any provider. No API keys and no Ollama were available on the development machine. Run `tests/live` once a key or Ollama is set up.

Accuracy against the gold records, per source, is measured with:

```powershell
cd backend
.venv\Scripts\python scripts\evaluate.py --mode rules --limit 5            # free
.venv\Scripts\python scripts\evaluate.py --mode both --limit 5 --yes       # rules vs the configured provider
.venv\Scripts\python scripts\evaluate.py --mode litellm --limit 5 --yes    # LiteLLM only
```

## Open items (client-side)

- The client never supplied its own AutoCPV and category→CPV tables, the `notice_type` / `procurement_method` code tables, or the `identifier` recipe. Until then, AI CPV codes are a best effort and are marked `cpv_by_ai`.
- Mahatenders ZIP attachments return HTTP 403 (S3 Deep Archive). That is a limitation of the source.

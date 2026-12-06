# Sponsor Integrations & Verification Status

AwaazDesk keeps every sponsor integration isolated behind modular client modules in `backend/app/integrations/`, backed by environment variables, bounded timeouts (`INTEGRATION_TIMEOUT_SECONDS=12.0`), and retries (`INTEGRATION_MAX_RETRIES=2`).

## Verification Matrix (Honest Current Environment State)

| Integration | Code & SDK Status | Live Credentials in `.env` | Verified Behavior in This Workspace |
|---|---|---|---|
| **Gemini API** (`LLM_PROVIDER=gemini`) | Implemented (`httpx` REST client in `llm_provider.py`) | Not configured (`GEMINI_API_KEY` unset) | Provider selection verified in unit tests; deterministic demo mode active without key |
| **Olostep** (`olostep_client.py`) | Implemented (`/v1/searches`, `/v1/scrapes`, SQLite cache) | Not configured (`OLOSTEP_API_KEY` unset) | Caching, demo profile fallback, and mocked-HTTP extraction/401 error tests pass; **not live-tested against Olostep cloud** |
| **Crustdata** (`crustdata_client.py`) | Implemented (`/company/search`, `/company/enrich`, PII filter) | Not configured (`CRUSTDATA_API_KEY` unset) | Demo discovery, patient isolation, and mocked-HTTP header/PII-stripping tests pass; **not live-tested against Crustdata cloud** |
| **Cyberwave** (`cyberwave_client.py`) | Implemented with official `cyberwave==0.7.6` Python SDK | Not configured (`CYBERWAVE_API_KEY` unset) | Verified `unconfigured` & invalid-key `error` logging with real SDK (`cw.mqtt.connected` check); **not synced to live Cyberwave twin without token** |
| **Bitsbee Ops MCP** (`bitsbee_client.py`) | Investigated workspace MCP configs & plugin accounts | Not installed / `BITSBEE_MCP_URL` unset | Confirmed `connected: false`, `tested: true`, `status: "not_configured"`; local SQLite human-review workflow tested |

> **Important:** Mocked HTTP unit tests are strictly labeled as unit tests and are **never** represented as live third-party integration passes.

---

## Setup Instructions for Live Credentials

Copy `.env.example` to `.env` in the repository root (never commit `.env`):

### 1. Olostep
- Set `OLOSTEP_API_KEY=<your_olostep_api_key>`.
- Optional: adjust `OLOSTEP_CACHE_TTL_MINUTES=1440` (24-hour SQLite cache conserves credits).
- Endpoint: `POST /api/integrations/olostep/retrieve` with `{"query": "..."}` or `{"url": "https://..."}`.

### 2. Crustdata
- Set `CRUSTDATA_API_KEY=<your_crustdata_api_key>`.
- Uses `Authorization: Bearer <key>` and `x-api-version: 2025-11-01`.
- Endpoint: `POST /api/integrations/crustdata/discover` with `{"query": "..."}` or `{"domain": "..."}`.

### 3. Cyberwave
- Set `CYBERWAVE_API_KEY=<your_cyberwave_token>`, plus `CYBERWAVE_TWIN_ASSET_KEY` / `CYBERWAVE_TWIN_ID` / `CYBERWAVE_ENVIRONMENT_ID`.
- Endpoints: `GET /api/integrations/cyberwave/status`, `POST /api/integrations/cyberwave/catalog`, `POST /api/integrations/cyberwave/connect`, `POST /api/integrations/cyberwave/token-event`.

### 4. Bitsbee Ops MCP
- Investigation checked `list_plugin_accounts`, Marketplace catalog, and local `mcp_config.json` files: no Bitsbee Ops MCP server is installed in this environment.
- If you host a Bitsbee Ops MCP HTTP endpoint, set `BITSBEE_MCP_URL` and `BITSBEE_API_TOKEN` in `.env`; otherwise AwaazDesk transparently uses its local `human_review_tasks` workflow.

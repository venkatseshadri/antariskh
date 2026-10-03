# External Integrations

**Analysis Date:** 2026-10-03

## APIs & External Services

**Brokers:**
- Shoonya - Primary trade execution, fast market quotes (WebSocket + REST)
  - Auth: API Keys via external `.env` or YAML store
- Flattrade - Secondary broker for redundancy
  - SDK/Client: Direct REST/WS interaction

**AI / LLM:**
- DeepSeek - Primary reasoning engine for Crews (`deepseek-chat`)
  - SDK/Client: `authlib` / standard OpenAI compat REST calls, CrewAI integration
  - Auth: `DEEPSEEK_API_KEY`
- Anthropic / Claude - Meta-oversight and offline planning loops

**Observability:**
- AgentOps - Trace monitoring and session telemetry for Crews
  - Auth: API Key

## Data Storage

**Databases:**
- DuckDB
  - Connection: File-based (`data/market_data.db`, `data/static_metadata.db`)
  - Client: `duckdb` PyPI package
- SQLite
  - Connection: File-based (`tests/_cap_test.sqlite`)
  - Client: Python built-in `sqlite3`

**File Storage:**
- Local filesystem only (`data/`)

**Caching:**
- Redis
  - Purpose: L0 Entry Gate, Tick queues, ephemeral order states
  - Client: `redis` PyPI package

## Authentication & Identity

**Auth Provider:**
- Custom (Broker specific login tokens)
  - Implementation: Daily token refresh via `token_refresh_dual.py` stored locally

## Monitoring & Observability

**Error Tracking:**
- Local logs (`logs/*`) and Systemd output

**Logs:**
- Log files captured to disk (e.g., `logs/claude_feedback_run_*.json`) and rotated (`log_cleanup_cron`)
- `log_analyzer.py` watches files and routes escalations via Telegram

## CI/CD & Deployment

**Hosting:**
- Bare Metal / VM (Deployments mapped directly via systemctl `deploy/*.timer`, `deploy/*.service`)

**CI Pipeline:**
- None detected (Local test harness via `pytest` and `run_all.sh`)

## Environment Configuration

**Required env vars:**
- `DEEPSEEK_API_KEY`, `TRADE_MODE`, `LIVE_KEY`

**Secrets location:**
- Stored externally in `/root/.picoclaw/.security.yml` and local `.env` (Never committed)

## Webhooks & Callbacks

**Incoming:**
- Broker WebSocket callbacks: `on_feed_update`, `on_order_update`

**Outgoing:**
- Telegram bridging (`telegram_bridge.py` / `tools/notifications.py`) for system escalations

---

*Integration audit: 2026-10-03*

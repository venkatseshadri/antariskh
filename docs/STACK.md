# Technology Stack

**Analysis Date:** 2026-10-03

## Languages

**Primary:**
- Python 3.12+ (CPython) - Core trading logic, AI orchestration, EOD processing
- Bash - Deployment, cron jobs, dispatch scripts

**Secondary:**
- SQL (DuckDB/SQLite dialects) - Data capture and analytics

## Runtime

**Environment:**
- Python 3.12 (via virtual environment)
- Systemd / Cron - Daemons and task scheduling

**Package Manager:**
- pip / Python standard environment
- Lockfile: missing (No fixed `requirements.txt` / `poetry.lock` identified)

## Frameworks

**Core:**
- CrewAI - Agentic workflow orchestration (L1 logic)
- DeepSeek (via OpenAI wrapper) / Claude APIs - Underlying LLM models

**Testing:**
- Pytest - Deterministic tests, E2E simulated logic, dry-run harnesses

**Build/Dev:**
- Ruff - Linting (`F821` strict name checking)
- Promptfoo - Security / injection evaluation
- AgentOps - Agent observabilty

## Key Dependencies

**Critical:**
- `duckdb` - Main market data read/write columnar store (`varaha_data.duckdb`)
- `redis` - L0 Entry Gate & real-time fast path (0 LLM overhead)
- `sqlite3` - Local data capture sync / lightweight tracking
- `crewai` - Multi-agent framework

**Infrastructure:**
- `pyyaml` - Parsing PRD configs, constitution, rules
- `pydantic` - Data modeling for tool packets

## Configuration

**Environment:**
- Config mapping from JSON/yaml
- `.env` for secrets (API keys for DeepSeek, Shoonya, Telegram)

**Build:**
- `pyproject.toml` - Linting & Pytest configurations

## Platform Requirements

**Development:**
- Linux
- Redis server
- `bash` cron utilities

**Production:**
- Linux Host (systemd processes: `multitf-enricher-sensex.service`, etc.)

---

*Stack analysis: 2026-10-03*

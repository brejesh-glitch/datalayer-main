# datalayer

A **privacy-first, tiered agentic framework** that turns undocumented client databases into a living semantic layer and data dictionary — and then lets you query them in plain English — **without ever exposing raw data to an AI model**.

---

## Table of Contents

- [Why](#why)
- [How it works](#how-it-works)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [Quick Start: Local SQLite Demo](#quick-start-local-sqlite-demo)
- [PostgreSQL Database Integration (Local / Azure)](#postgresql-database-integration-local--azure)
- [Bring Your Own Data](#bring-your-own-data)
- [Asking Questions (Q&A Agent)](#asking-questions-qa-agent)
- [Project Layout](#project-layout)
- [Configuration Reference](#configuration-reference)
- [Running the Tests](#running-the-tests)
- [Documentation & Developer Guides](#documentation--developer-guides)

---

## Why

Every new data engagement burns weeks figuring out what the client's data actually *means*. Schema documentation is often stale or absent, and sometimes even the clients themselves do not fully understand the legacy relationships. 

`datalayer` reconstructs this understanding in days instead of weeks by inferring semantic definitions from the data's *shape, metadata, and usage*, generating evidence-backed claims, and automatically compiling them into dbt-compatible semantic layers and BI models.

---

## How it works

```
Perceive → Hypothesize → Verify → Persist (loop, reprioritizing by value × uncertainty)
```

The loop separates structural metadata extraction from model reasoning with a hard privacy boundary:

```
  In-Boundary (Client Environment)       | Gateway |        Out-of-Boundary (Hosted Brain)
─────────────────────────────────────────┼─────────┼────────────────────────────────────────
 Collectors (Reads data, runs profiles,  │ Release │  Hypothesizer (Claims & semantic inferences)
 computes fingerprints locally)          │ Filter  │  Verifier (Evaluates evidence, logs assertions)
                                         │         │  SME Escalation Queue (Flags risky claims)
                                         │         │  Ledger Store (Versioned dictionary)
```

### Privacy Tiers

Raw rows or individual records are rejected at the egress boundary regardless of classification. Only privacy-safe artifacts are released:

| Tier | What crosses the boundary |
|------|--------------------------|
| **Tier 0** | Schema metadata + statistical column fingerprints + relation aggregates (always active) |
| **Tier 1** | Facts derived from query logs, dbt/ETL metadata, and BI models |
| **Tier 2** | Controlled natural language queries executed by a localized sensor model inside the client boundary |

---

## Prerequisites

| Requirement | Version |
|-------------|---------|
| Python | ≥ 3.11 |
| Database | SQLite or PostgreSQL (Local or Azure-hosted) |
| `uv` or `pip` | Recent release |
| Gemini API Key | Required for LLM-backed profiling and Q&A (optional for heuristic setup) |

---

## Installation

```bash
# 1. Clone the repository
git clone https://github.com/brejesh-glitch/dzruptiv-pilot-works.git
cd dzruptiv-pilot-works/datalayer-main

# 2. Set up virtual environment
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# 3. Install datalayer package with extras
pip install -e ".[dev,llm,postgres]"
```

> **Using `uv`?**
> ```bash
> uv venv && source .venv/bin/activate
> uv pip install -e ".[dev,llm,postgres]"
> ```

---

## Quick Start: Local SQLite Demo

The repository ships with an automotive dealership dataset under `data/` containing synthetic tables for customers, sales, vehicles, and employees.

### Step 1: Run the Database & Semantic Discovery Pipeline
```bash
python examples/setup_database.py
```
This loads local CSV files to a local `data.db` SQLite file and runs the orchestrator loop, writing:
* `out/ledger.json` — Discovered claims (data dictionary facts, schemas, and relationships).
* `out/dictionary.md` — Human-readable data dictionary.
* `out/dbt/` — Published dbt schemas and YAML configurations.

### Step 2: Ask Plain English Questions
Set your `GEMINI_API_KEY` in a `.env` file or terminal:
```bash
export GEMINI_API_KEY="AIzaSy..."
python examples/ask_questions.py
```
Type your query (e.g., `"What is the average sale price per vehicle model?"`) to receive formatted aggregate answers securely checked for PII.

---
## PostgreSQL Database Integration (Local / Azure)

For general PostgreSQL databases (including local servers or cloud instances like Azure Database for PostgreSQL), `datalayer` uses the built-in PostgreSQL database adapter.

### Step 1: Configure Credentials in `.env`
Set the connection details in your `.env` file or environment variables:
```env
POSTGRES_DSN = postgresql://postgres:root@localhost:5432/postgres
```

### Step 2: Load Local CSVs to PostgreSQL
Execute the database loader script:
```bash
python examples/setup_postgres_database.py
```
This script connects to the PostgreSQL server, ensures the target database (`datalayer`) exists, creates it if necessary, and uploads your local CSV data tables.

### Step 3: Run the Profiling and Semantic Pipeline against PostgreSQL
Run the orchestrator loop against your PostgreSQL server:
```bash
python examples/setup_postgres_pipeline.py
```
Alternatively, you can run it via the CLI:
```bash
datalayer --postgres "$POSTGRES_DSN" --schema public --out ./out_postgres --publish
```

---

## Bring Your Own Data

### Local SQLite Database
```bash
datalayer --sqlite path/to/your.db --out ./out --publish
```

### CSV Directory
```bash
datalayer --csv-dir path/to/folder --out ./out --publish
```

### PostgreSQL DB
```bash
datalayer --postgres "postgresql://user:pass@host:5432/db" --schema public --out ./out --publish
```

---

## Asking Questions (Q&A Agent)

The reactive Question Agent acts as the user interface to query the database. It compiles plans against only confirmed (signed-off) schemas, generates aggregate queries, runs them inside the boundary, and summarizes the findings:

* **Supported Questions:** `How many sales did we make last month?`, `What is the total revenue by store?`.
* **Blocked Questions:** Invidual rows, direct PII selections (`Show me email addresses for customer ID 12`), or off-topic queries are blocked at the relevance and security boundaries.

Each interactive query writes a comprehensive audit trail to `out_llm/session_<timestamp>/query_N.json`.

---

## Project Layout

```
datalayer-main/
├── data/                           # Sample CSV dataset (dealerships, sales, vehicles, maintenance)
├── examples/
│   ├── setup_database.py           # Local SQLite pipeline loader
│   ├── ask_questions.py            # CLI natural language question prompt
│   ├── run_demo.py                 # Fully offline pipeline demo
│   ├── api_server.py               # REST API server (FastAPI wrapper)
│   ├── setup_postgres_database.py  # PostgreSQL database CSV uploader
│   └── setup_postgres_pipeline.py  # PostgreSQL profiling orchestrator
├── src/datalayer/
│   ├── security_boundary/          # Privacy protection, Gateway, payload inspection
│   ├── sql_generation/             # NLP-to-SQL planner, compiler, and safety reviewers
│   │   └── semantic/               # Semantic layer compiler & dbt publisher
│   └── metadata_setup/             # Collectors, hypothesizers, and claim ledgers
│       ├── collectors/             # Database introspection & profiling adapters
│       ├── inference/              # Heuristic & LLM reasoning logic
│       ├── ledger/                 # Versioned claim ledger (LedgerStore)
│       └── loop/                   # orchestrator logic
├── tests/                          # Automated unit and integration tests
├── docs/                           # Manuals, runtime playbooks, and plans
├── out/                            # Local SQLite generated outputs
└── out_postgres/                   # PostgreSQL database generated outputs
```

---

## Configuration Reference

### Optional Extras Dependencies
* `dev`: Pytest, Ruff linting, mypy.
* `llm`: Google Gemini GenAI Python SDK.
* `postgres`: `psycopg2-binary` driver for PostgreSQL databases.

### Environment Variables
* `GEMINI_API_KEY`: Google Gemini API key.
* `POSTGRES_DSN`: PostgreSQL database DSN url.

---

## Running the Tests

Ensure tests run and pass locally with zero API key dependencies:
```bash
pytest -q
```

---

## Documentation & Developer Guides

For deep-dives, please check the following markdown files:
* **Rule Book & Invariants**: [`AGENTS.md`](AGENTS.md)
* **User Operations Manual**: [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md)
* **Codebase Development Guide**: [`docs/agents/DEV_HANDOFF.md`](docs/agents/DEV_HANDOFF.md)
* **Engagement Execution Playbook**: [`docs/agents/RUNTIME_PLAYBOOK.md`](docs/agents/RUNTIME_PLAYBOOK.md)
* **System Design Rationale**: [`docs/plans/2026-05-22-agentic-data-understanding-framework-design.md`](docs/plans/2026-05-22-agentic-data-understanding-framework-design.md)

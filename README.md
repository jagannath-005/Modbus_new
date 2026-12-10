# Modbus Register & Instruction Extractor

A FastAPI + PostgreSQL ingestion service (with a built-in lightweight web UI) for extracting Modbus register maps, coils, command-interface instructions, and reference lookup tables from **Excel** (`.xlsx`, `.xlsm`, `.xls`), **CSV** (`.csv`), and **PDF** (`.pdf`) files, selecting/classifying relevant items, previewing them for confirmation, and persisting them relationally in **PostgreSQL**.

## Features

- **Multi-Format Parsing**
  - **Excel / CSV** (`openpyxl`, `xlrd`, `csv`): Detects header rows automatically, handles multi-product checkmark columns (`Y`, `O`, `P`, `R`, `X`, `✓`, `Yes`, `1`), tracks `Category > Sub Cat 1 > Sub Cat 2` hierarchies, skips hierarchy-only section rows, and extracts multiple tables from the same sheet:
    - Holding / Input Registers (address, range, data type, word size, unit, scale factor, access mode `R`/`W`/`R/W`/`RWC`, default value, non-volatile `NV`, user notes, and parsed enum/bitmask mappings)
    - Coils / Discrete Inputs (`Reference Register`, `Bit`, `Coil`, `Publish`)
    - Command Interface Instructions (`Subsystem`, `Command Name`, `Command Number`, `Command Tag`, multi-column `Parameters`, `User Notes`, `Allowed for Unprotected Command Interface`)
    - Reference Tables (`Data Type` specs and `Unit Codes`)
  - **PDF** (`pdfplumber`, `pymupdf`): Extracts single-product multi-page register tables with chapter heading detection and optional OpenAI-compatible LLM fallback for unstructured pages.
- **Service Selection & Preview/Confirm Workflow**
  - Automatically deduplicates rows, classifies categories (`measurement`, `settings`, `control`, `diagnostics`), filters out `Reserved` / `Not used` placeholders by default, and stages a preview job (`POST /api/ingest/preview`) so you can review or toggle items before committing (`POST /api/ingest/commit/{job_id}`).
- **Relational PostgreSQL Storage**
  - Stores normalized entities with deduplicated register/command definitions and physically separated Accepted / Rejected register tables (`vendors`, `product_ranges`, `products`, `registers`, `accepted_registers`, `rejected_registers`, `modbus_commands`, `product_commands`, `range_reference_data`, `ingestion_jobs`).

## Project Structure

```text
.
├── app/
│   ├── api/
│   │   └── routes.py                # FastAPI endpoints
│   ├── db/
│   │   ├── models.py                # SQLAlchemy 2.0 ORM models
│   │   └── session.py               # Engine, session, and init_db()
│   ├── schemas/
│   │   └── ingestion.py             # Pydantic v2 request/response schemas
│   ├── services/
│   │   ├── parsers/
│   │   │   ├── base.py              # Normalization helpers & dataclasses
│   │   │   ├── excel_parser.py      # Multi-table Excel/CSV parser
│   │   │   ├── pdf_parser.py        # Multi-page PDF table parser
│   │   │   └── llm_fallback.py      # Optional OpenAI-compatible PDF fallback
│   │   ├── ingestion_service.py     # Preview staging & batch DB commit
│   │   └── selection_service.py     # Deduplication, classification & filtering
│   ├── static/
│   │   └── index.html               # Lightweight browse/preview/explorer UI
│   ├── config.py                    # Settings loaded from .env
│   └── main.py                      # FastAPI application entrypoint
├── tests/
│   ├── conftest.py                  # Synthetic Excel, PDF, and CSV fixtures
│   ├── test_parsers.py              # Parser unit tests
│   └── test_selection_and_api.py    # End-to-end API & DB tests
├── .env.example
├── docker-compose.yml               # PostgreSQL 16 service
├── pyproject.toml
└── requirements.txt
```

## Prerequisites

- Python 3.12+
- PostgreSQL 16 (via Docker Desktop or a local/remote PostgreSQL server)

## Setup & Running

1. **Install Python dependencies**:
   ```powershell
   pip install -r requirements.txt
   ```

2. **Create `.env`** from `.env.example`:
   ```powershell
   Copy-Item .env.example .env
   ```
   Default `DATABASE_URL` in `.env.example`:
   ```env
   DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/modbus_registry
   ```
   *(Optional)* To enable the LLM fallback for unstructured PDFs, set `LLM_FALLBACK_ENABLED=true`, `LLM_API_KEY`, `LLM_API_BASE`, and `LLM_MODEL` in `.env`.

3. **Start PostgreSQL**:
   - **Using Docker Compose**:
     ```powershell
     docker compose up -d
     ```
   - **Or using your own PostgreSQL**: Ensure the server is running and the target database in `DATABASE_URL` exists.

4. **Start the FastAPI server** (tables are created automatically on startup):
   ```powershell
   python -m uvicorn app.main:app --reload --port 8000
   ```

5. **Open in browser**:
   - **Web UI**: `http://localhost:8000`
   - **Swagger API Docs**: `http://localhost:8000/docs`

## Stopping the App

- Press `Ctrl+C` in the terminal running `uvicorn`.
- Stop the PostgreSQL Docker container (data volume is preserved):
  ```powershell
  docker compose stop
  ```

## API Endpoints

- `GET /api/health` — Database & service health check
- `POST /api/ingest/preview` — Upload `.xlsx`/`.xlsm`/`.xls`/`.csv`/`.pdf` file(s) with `vendor`, `range_name`, and optional `models`
- `POST /api/ingest/commit/{job_id}` — Confirm selections and persist to PostgreSQL
- `GET /api/jobs/{job_id}` — Inspect staged or committed job data
- `GET /api/products` — List saved vendors, ranges, products, and register/command counts
- `GET /api/products/{product_id}/registers` — Query registers & coils for a product
- `GET /api/products/{product_id}/commands` — Query command instructions for a product
- `GET /api/ranges/{range_id}/reference-data` — Query saved data type & unit code reference tables

## Running Tests

Run the automated test suite (uses an isolated temporary SQLite DB by default):

```powershell
python -m pytest -v
```

To run the integration tests against a PostgreSQL test database:

```powershell
$env:TEST_DATABASE_URL="postgresql+psycopg://postgres:postgres@localhost:5432/modbus_registry_test"
python -m pytest -v
```

## Deploying to the Web (Render + Managed Postgres / Neon)

This repository includes a production [Dockerfile](Dockerfile) and [render.yaml](render.yaml) Blueprint for one-click GitHub deployment.

### Option A: One-Click Render Blueprint (Render Web Service + Managed Postgres)
1. Push this repo to GitHub (already linked to `Modbus_new`).
2. In the **Render Dashboard**, choose **New → Blueprint** and select your `Modbus_new` repository.
3. Render reads `render.yaml` and automatically provisions:
   - The `modbus-register-extractor` Docker web service (health check at `/api/health`)
   - The `modbus-postgres` managed PostgreSQL database (linked to `DATABASE_URL`)
   - Auto-generated `APP_ACCESS_PASSWORD` (HTTP Basic Auth protecting the UI & API while keeping `/api/health` open)
4. When prompted during Blueprint setup, paste your `LLM_API_KEY` (e.g., Gemini API key).

### Option B: Render Web Service + External Neon PostgreSQL
*(Useful if you want an always-available free serverless Postgres without Render's 90-day free DB expiry.)*
1. Create a free project in **Neon** and copy the Postgres connection string (e.g., `postgresql://user:pass@ep-xxx.aws.neon.tech/neondb?sslmode=require`).
2. Deploy the web service on **Render** (`runtime: docker`), and set `DATABASE_URL` to your Neon connection string — `normalize_database_url()` automatically adapts `postgres://` and `postgresql://` URLs to `postgresql+psycopg://` while preserving SSL parameters.
3. Set `LLM_API_KEY`, `LLM_API_BASE`, `LLM_MODEL`, `LLM_FALLBACK_ENABLED=true`, `APP_ACCESS_USERNAME`, and `APP_ACCESS_PASSWORD` in Render **Environment Variables**.

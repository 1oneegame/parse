# MedServicePrice KDL Parser

FastAPI service for collecting and serving medical service prices from KDL Olymp. The current implementation stores data in Supabase Postgres, serves results from the database, and keeps the KDL HTML parser separate so more sources can be added later.

## What This Project Does

- Fetches KDL price list pages by city, for example `https://www.kdlolymp.kz/pricelist/astana`.
- Parses service cards from the public HTML page.
- Stores parsed services in PostgreSQL.
- Serves cached data from PostgreSQL through a FastAPI endpoint.
- Runs an automatic sync on startup and then repeats it every 24 hours.

## Current Scope

This is the current MVP scope only.

- One FastAPI app entrypoint.
- One KDL source parser.
- Supabase Postgres storage.
- Daily refresh job.
- No service normalization yet.
- No multi-source parser registry yet.

## Requirements

- Python 3.14+ with `venv`
- Supabase Postgres or PostgreSQL 14+ or newer
- Windows PowerShell or a similar shell

## Installation

### 1. Clone or open the project

Open the folder:

`C:\Users\aizha\medhack\parse`

### 2. Create a virtual environment

```powershell
py -m venv .venv
```

### 3. Activate the virtual environment

```powershell
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks activation, run this once in the current terminal session:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
```

### 4. Install dependencies

```powershell
pip install -r requirements.txt
```

## Supabase Setup

Create a Supabase project and copy the database connection strings from the Supabase dashboard.

You need two URLs:

- `DATABASE_URL` - runtime connection string used by the FastAPI app

Example environment variables:

```powershell
$env:DATABASE_URL = "postgresql://postgres.[project-ref]:[password]@aws-0-[region].pooler.supabase.com:5432/postgres"
```

The Supabase dashboard shows the exact values under **Connect**.

### Using a `.env` file

You can store the values in a local `.env` file in the project root. The format must not use spaces around `=`:

```env
DATABASE_URL=postgresql://postgres.[project-ref]:[password]@aws-0-[region].pooler.supabase.com:5432/postgres
```

Important: the app currently reads values from environment variables. If you keep them in `.env`, make sure your shell or launcher actually loads that file before starting `uvicorn`.

For a ready-made template, copy [`.env.example`](.env.example) to `.env` and fill in your Supabase values.

## Running The App

Start the API with Uvicorn:

```powershell
uvicorn main:app --reload
```

The app will:

- validate the database connection,
- create the required tables and indexes if they do not exist,
- try to sync Astana data on startup,
- start a background daily sync loop,
- serve cached data from PostgreSQL.

## API

### Health check

```http
GET /
```

Response:

```json
{
  "message": "Ok"
}
```

### Get services for a city

```http
GET /pricelist/{city}
```

Example:

```http
GET /pricelist/astana
```

Optional query parameter:

- `limit` - maximum number of records to return, from `1` to `1000`

Example response:

```json
{
  "city": "astana",
  "count": 1,
  "services": [
    {
      "service_id": 1,
      "source_name": "kdlolymp",
      "source_url": "https://www.kdlolymp.kz/pricelist/astana",
      "city": "astana",
      "service_name_raw": "Клинический анализ крови",
      "category": "Гематология",
      "price_kzt": 1000,
      "duration_days": 1,
      "currency": "KZT",
      "href": "/services/test",
      "url": "https://www.kdlolymp.kz/services/test",
      "parsed_at": "2026-06-27T12:00:00Z",
      "is_active": true
    }
  ]
}
```

If there is no cached data for the requested city, the API returns `404`.

## How The Sync Works

The current sync flow is:

1. Fetch the KDL pricelist page for a city.
2. Parse the HTML service cards.
3. Convert price and duration into typed values.
4. Upsert rows into Supabase Postgres.
5. Mark the sync run as success or failure.

The scheduler runs once on startup and then every 24 hours.

## Data Model

The database currently stores raw KDL-derived service rows with fields such as:

- `service_id`
- `source_name`
- `source_url`
- `city`
- `service_name_raw`
- `category`
- `price_kzt`
- `duration_days`
- `currency`
- `href`
- `url`
- `parsed_at`
- `is_active`

Sync history is stored separately in `sync_runs`.

## Project Structure

- `main.py` - FastAPI app and route wiring
- `parser.py` - KDL HTML parser and fetch helpers
- `db.py` - PostgreSQL repository and connection handling
- `sync.py` - KDL sync service that writes to PostgreSQL
- `scheduler.py` - daily sync loop
- `data.txt` - hackathon requirements and notes

## Current Limitations

- Only KDL Olymp is implemented right now.
- Normalization and service dictionary matching are not implemented yet.
- The daily scheduler currently seeds Astana on startup.
- Other cities are supported in the parser, but they will only return data after they have been synced into PostgreSQL.
- There is no separate manual sync endpoint yet.

## MCP Notes

If you want to use the Supabase MCP server from GitHub Copilot, authenticate it after adding the MCP entry in Copilot settings. The exact auth flow depends on your Copilot setup, but the server URL is:

```text
https://mcp.supabase.com/mcp?project_ref=nwswiwaskvmcddrdnhli

## Why Alembic Was Removed

Alembic is useful when you want versioned schema migrations as the database evolves. For this MVP, the project only has two tables and the schema is small enough to create automatically at startup, so the migration layer was removed to keep setup simpler.

If the schema grows later, Alembic can be added back without changing the API layer.
```

## Next Planned Improvements

- Add normalization and service dictionary matching.
- Add more source parsers.
- Add a manual sync endpoint.
- Add freshness checks and better sync status reporting.

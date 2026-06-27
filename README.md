# MedServicePrice Backend

Backend MVP for aggregating medical service prices in Kazakhstan.

Current implementation focuses on the **backend only** and covers:

- public HTML parsing for `kdlolymp.kz`
- PostgreSQL storage
- separate raw fetch storage for audit
- daily scheduled sync and manual sync endpoint
- normalization against a seeded service catalog
- unmatched queue for manual mapping
- search, clinic card, compare, history and map-marker APIs

## Implemented backend features

### Data collection

- automatic sync on startup and then on schedule
- manual sync via API
- request delay between source requests
- `robots.txt` check before fetching
- sync run logging with status and error text
- deduplication by `(source_name, city, href)`
- deactivation of services missing from the latest sync
- stale data policy: only active records parsed in the last 30 days are returned by search endpoints

### Storage

- `clinics` — clinic/source entity for search and clinic card
- `service_records` — active service rows
- `raw_fetches` — raw HTML fetches retained for audit
- `sync_runs` — sync history
- `service_catalog` — normalized service dictionary
- `unmatched_queue` — unresolved raw service names
- `price_history` — price snapshots

### API

- `/search`
- `/catalog`
- `/unmatched`
- `/clinics`
- `/clinics/{clinic_id}`
- `/services/{service_id}/history`
- `/compare`
- `/map/clinics`
- `/cities`
- `/categories`
- `/sync/{city}`
- `/sync/status`

## Project structure

- `main.py` — FastAPI app and API routes
- `parser.py` — KDL fetcher, robots/rate-limit logic, HTML parsing
- `sync.py` — sync workflow and normalization integration
- `db.py` — schema initialization and repository methods
- `normalizer.py` — raw-to-catalog matcher
- `catalog_seed.py` — seeded normalized service catalog
- `scheduler.py` — daily background scheduler
- `data.txt` — original hackathon requirements

## Requirements

- Python 3.12+
- PostgreSQL 14+
- `DATABASE_URL` environment variable

## Installation

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Environment variables

Required:

```env
DATABASE_URL=postgresql://user:password@host:5432/dbname
```

Optional:

```env
LOG_LEVEL=INFO
SYNC_CITIES=astana,almaty,shymkent
REQUEST_DELAY_SECONDS=1.0
```

## Run

```powershell
uvicorn main:app --reload
```

On startup the app will:

1. initialize or upgrade the schema,
2. seed the normalization catalog,
3. backfill clinic links for old records,
4. start the background scheduler.

## Main endpoints

### Health

```http
GET /
```

### Manual sync

```http
POST /sync/astana
```

### Sync history

```http
GET /sync/status
```

### Search

```http
GET /search?q=оак&city=astana&category=laboratory&min_price=500&max_price=5000&sort_by=price_asc
```

Supported query params:

- `q`
- `city`
- `category`
- `min_price`
- `max_price`
- `rating_min`
- `has_online_booking`
- `sort_by=price_asc|price_desc|updated_at|updated_at_asc`
- `limit`
- `offset`

### Catalog for autocomplete

```http
GET /catalog?q=кров
```

### Add or update catalog entry

```http
POST /catalog
Content-Type: application/json

{
  "name": "Общий анализ крови (ОАК)",
  "category": "laboratory",
  "synonyms": ["оак", "общий анализ крови"]
}
```

### Unmatched queue

```http
GET /unmatched
```

### Resolve unmatched item

```http
POST /unmatched/12/resolve
Content-Type: application/json

{
  "catalog_id": "...uuid..."
}
```

### Clinics

```http
GET /clinics?city=astana
GET /clinics/{clinic_id}
```

### Price history

```http
GET /services/{service_id}/history
```

### Compare clinics

```http
GET /compare?clinic_ids=<uuid1>&clinic_ids=<uuid2>&q=оак
```

### Clinic markers for map UIs

```http
GET /map/clinics?city=astana
```

## Current limitations

- only one source parser is implemented right now: `kdlolymp.kz`
- different sites still need separate parser analysis and source-specific extractors
- geocoordinates depend on what is available in the source page metadata
- rating and online booking filters are structurally supported, but source coverage depends on parsed data

## Notes on TЗ alignment

This backend now covers the core backend requirements from `data.txt` except multi-source parser implementation and frontend UI. The code is structured so that new source-specific parsers can be added later without rewriting the storage and API layers.

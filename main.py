from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from psycopg import OperationalError
from pydantic import BaseModel, Field

from db import get_service_repository, initialize_database
from iteka_sync import ItekaSync, create_iteka_sync
from parser import normalize_city
from scheduler import DEFAULT_INTERVAL_SECONDS, SyncScheduler
from sync import create_sync_service

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


def _parse_scheduler_cities() -> list[str]:
    raw_value = os.getenv("SYNC_CITIES", "astana")
    return [normalize_city(city) for city in raw_value.split(",") if city.strip()]


def _parse_sync_interval() -> int:
    raw = os.getenv("SYNC_INTERVAL_SECONDS", "")
    try:
        value = int(raw)
        return value if value > 0 else DEFAULT_INTERVAL_SECONDS
    except (ValueError, TypeError):
        return DEFAULT_INTERVAL_SECONDS


@asynccontextmanager
async def lifespan(app: FastAPI):
    repository = get_service_repository()
    service = create_sync_service(repository)
    database_ready = True
    scheduler = None

    iteka_service = create_iteka_sync(repository)

    try:
        initialize_database(repository)
    except OperationalError:
        database_ready = False
        logger.exception("Database initialization failed")
    else:
        scheduler = SyncScheduler(
            service=service,
            cities=_parse_scheduler_cities(),
            interval_seconds=_parse_sync_interval(),
            iteka_service=iteka_service,
        )
        scheduler.start()

    app.state.repository = repository
    app.state.sync_service = service
    app.state.iteka_service = iteka_service
    app.state.scheduler = scheduler
    app.state.database_ready = database_ready

    yield

    if scheduler is not None:
        scheduler.stop()
    repository.close()


app = FastAPI(
    title="MedServicePrice Backend",
    description="Backend for medical service price aggregation, normalization and search.",
    version="0.2.0",
    lifespan=lifespan,
)


class CatalogCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    category: str = Field(min_length=2, max_length=64)
    synonyms: list[str] = Field(default_factory=list)


class ResolveUnmatchedRequest(BaseModel):
    catalog_id: str


class SearchResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[dict]


class ClinicsResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[dict]


def _require_database():
    if not getattr(app.state, "database_ready", True):
        raise HTTPException(status_code=503, detail="Database is not available")
    return app.state.repository


@app.get("/")
def root():
    return {
        "message": "Ok",
        "database_ready": getattr(app.state, "database_ready", False),
        "features": [
            "daily_sync",
            "manual_sync",
            "search",
            "catalog",
            "normalization_queue",
            "clinic_card",
            "price_history",
            "comparison",
            "map_markers",
            "iteka_drugs",
            "iteka_pharmacies",
            "iteka_price_history",
        ],
    }


@app.post("/sync/{city}", status_code=202)
def sync_city(city: str, background_tasks: BackgroundTasks):
    """Синк KDL в фоне. Возвращает 202 немедленно. Прогресс — GET /sync/status."""
    _require_database()
    city_n = normalize_city(city)
    background_tasks.add_task(app.state.sync_service.sync_city, city_n)
    return {
        "city": city_n,
        "status": "started",
        "note": "track progress via GET /sync/status",
    }


@app.get("/sync/status")
def sync_status(limit: int = Query(default=20, ge=1, le=200)):
    repository = _require_database()
    return {
        "runs": repository.list_sync_runs(limit=limit),
    }


@app.get("/search", response_model=SearchResponse)
def search_services(
    q: str | None = Query(default=None, min_length=1),
    city: str | None = Query(default=None),
    category: str | None = Query(default=None),
    min_price: int | None = Query(default=None, ge=0),
    max_price: int | None = Query(default=None, ge=0),
    rating_min: float | None = Query(default=None, ge=0, le=5),
    has_online_booking: bool | None = Query(default=None),
    sort_by: str = Query(default="price_asc"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    repository = _require_database()
    return repository.search_services(
        q=q,
        city=city,
        category=category,
        min_price=min_price,
        max_price=max_price,
        rating_min=rating_min,
        has_online_booking=has_online_booking,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
    )


@app.get("/pricelist/{city}")
def get_pricelist(city: str, limit: int | None = Query(default=None, ge=1, le=1000)):
    repository = _require_database()
    services = repository.list_services(city=city, limit=limit)
    if not services:
        raise HTTPException(
            status_code=404, detail=f"No cached services found for {city}"
        )
    return {
        "city": normalize_city(city),
        "count": len(services),
        "services": services,
    }


@app.get("/catalog")
def list_catalog(
    q: str | None = Query(default=None, min_length=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    repository = _require_database()
    return {
        "items": repository.list_catalog(q=q, limit=limit),
    }


@app.post("/catalog")
def create_catalog_entry(payload: CatalogCreateRequest):
    repository = _require_database()
    return repository.create_catalog_entry(
        name=payload.name.strip(),
        category=payload.category.strip(),
        synonyms=[syn.strip() for syn in payload.synonyms if syn.strip()],
    )


@app.get("/unmatched")
def list_unmatched(
    limit: int = Query(default=100, ge=1, le=500), unresolved_only: bool = True
):
    repository = _require_database()
    return {
        "items": repository.list_unmatched(
            limit=limit, unresolved_only=unresolved_only
        ),
    }


@app.post("/unmatched/{unmatched_id}/resolve")
def resolve_unmatched(unmatched_id: int, payload: ResolveUnmatchedRequest):
    repository = _require_database()
    try:
        return repository.resolve_unmatched(
            unmatched_id=unmatched_id, catalog_id=payload.catalog_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/clinics", response_model=ClinicsResponse)
def list_clinics(
    city: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    repository = _require_database()
    return repository.list_clinics(city=city, limit=limit, offset=offset)


@app.get("/clinics/{clinic_id}")
def get_clinic(clinic_id: str):
    repository = _require_database()
    clinic = repository.get_clinic(clinic_id)
    if clinic is None:
        raise HTTPException(status_code=404, detail="Clinic not found")
    return clinic


@app.get("/services/{service_id}/history")
def get_service_history(service_id: str):
    repository = _require_database()
    history = repository.get_service_history(service_id)
    if not history:
        raise HTTPException(status_code=404, detail="Service history not found")
    return {
        "service_id": service_id,
        "history": history,
    }


@app.get("/compare")
def compare_clinics(
    clinic_ids: list[str] = Query(default=[]),
    q: str | None = Query(default=None, min_length=1),
):
    repository = _require_database()
    if not clinic_ids:
        raise HTTPException(status_code=400, detail="Provide at least one clinic_id")
    if len(clinic_ids) > 4:
        raise HTTPException(
            status_code=400, detail="You can compare up to 4 clinics at once"
        )
    return {
        "items": repository.compare_clinics(clinic_ids=clinic_ids, q=q),
    }


@app.get("/map/clinics")
def clinic_markers(city: str | None = Query(default=None)):
    repository = _require_database()
    return {
        "items": repository.list_clinic_markers(city=city),
    }


# ── i-teka drugs ──────────────────────────────────────────────────────────────


@app.get("/drugs")
def list_drugs(
    city: str = Query(default="astana"),
    q: str | None = Query(default=None, min_length=1),
    prescription: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    repository = _require_database()
    return repository.list_iteka_drugs(
        city=normalize_city(city),
        q=q,
        prescription=prescription,
        limit=limit,
        offset=offset,
    )


@app.get("/drugs/{slug}")
def get_drug(slug: str, city: str = Query(default="astana")):
    repository = _require_database()
    city_n = normalize_city(city)
    drug = repository.get_iteka_drug(slug=slug, city=city_n)
    if drug is None:
        raise HTTPException(status_code=404, detail="Drug not found")

    # On-demand: detail_fetched_at IS NULL → детальная страница ещё не загружалась.
    # После первого фетча флаг ставится — следующие запросы идут только из БД.
    if drug.get("detail_fetched_at") is None:
        iteka_service = getattr(app.state, "iteka_service", None)
        if iteka_service:
            try:
                iteka_service.fetch_drug_detail_and_save(city_n, drug)
                drug = repository.get_iteka_drug(slug=slug, city=city_n) or drug
            except Exception:
                logger.warning("On-demand fetch failed for slug=%s", slug)

    return drug


@app.get("/drugs/{slug}/pharmacies")
def get_drug_pharmacies(
    slug: str,
    city: str = Query(default="astana"),
    sort_by: str = Query(default="price_asc"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    repository = _require_database()
    city_n = normalize_city(city)
    drug = repository.get_iteka_drug(slug=slug, city=city_n)
    if drug is None:
        raise HTTPException(status_code=404, detail="Drug not found")

    # On-demand: если аптек ещё нет в КэШе — загрузить сейчас (первый запрос ≈ 3-10 с,
    # дальше мгновенно из БД)
    if not repository.has_iteka_drug_offers(slug, city_n):
        iteka_service = getattr(app.state, "iteka_service", None)
        if iteka_service:
            try:
                iteka_service.fetch_drug_detail_and_save(city_n, drug)
            except Exception:
                logger.warning("On-demand pharmacy fetch failed for slug=%s", slug)

    pharmacies = repository.get_iteka_drug_pharmacies(
        slug=slug,
        city=city_n,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
    )
    return {**pharmacies, "drug": drug}


@app.get("/drugs/{slug}/history")
def get_drug_price_history(slug: str, city: str = Query(default="astana")):
    repository = _require_database()
    history = repository.get_iteka_drug_price_history(
        slug=slug, city=normalize_city(city)
    )
    return {"drug_slug": slug, "city": normalize_city(city), "history": history}


@app.post("/sync/drugs/{city}", status_code=202)
def sync_drugs(city: str, background_tasks: BackgroundTasks):
    """
    Полный синк в фоне: каталог + цены всех аптек. Может занимать часы.
    Возвращает 202 немедленно. Прогресс — GET /sync/status.
    """
    _require_database()
    iteka_service: ItekaSync | None = getattr(app.state, "iteka_service", None)
    if iteka_service is None:
        raise HTTPException(
            status_code=503, detail="Iteka sync service is not available"
        )
    city_n = normalize_city(city)
    lock = iteka_service._get_city_lock(city_n)
    if not lock.acquire(blocking=False):
        raise HTTPException(
            status_code=409, detail=f"Sync for {city_n!r} already running"
        )
    lock.release()  # проверили, освободили — sync_city сам захватит при старте
    background_tasks.add_task(iteka_service.sync_city, city_n)
    return {
        "city": city_n,
        "status": "started",
        "note": "track progress via GET /sync/status",
    }


@app.post("/sync/drugs/{city}/catalog", status_code=202)
def sync_drugs_catalog(
    city: str,
    background_tasks: BackgroundTasks,
    max_pages: int = Query(
        default=1200,
        ge=1,
        le=1200,
        description=(
            "Количество страниц каталога (30 лекарств/страница). "
            "50 → ~1500 лекарств за ~10 с. "
            "1200 → весь каталог за ~4 мин."
        ),
    ),
):
    """
    Параллельный синк каталога в фоне (20 воркеров).
    Возвращает 202 немедленно. Прогресс — GET /sync/status.
    """
    _require_database()
    iteka_service: ItekaSync | None = getattr(app.state, "iteka_service", None)
    if iteka_service is None:
        raise HTTPException(
            status_code=503, detail="Iteka sync service is not available"
        )
    city_n = normalize_city(city)
    lock = iteka_service._get_city_lock(city_n)
    if not lock.acquire(blocking=False):
        raise HTTPException(
            status_code=409, detail=f"Sync for {city_n!r} already running"
        )
    lock.release()
    background_tasks.add_task(iteka_service.sync_catalog_only, city_n, max_pages)
    return {
        "city": city_n,
        "max_pages": max_pages,
        "estimated_drugs": max_pages * 30,
        "status": "started",
        "note": "track progress via GET /sync/status",
    }


@app.get("/cities")
def list_cities():
    repository = _require_database()
    return {
        "items": repository.list_cities(),
    }


@app.get("/categories")
def list_categories():
    repository = _require_database()
    return {
        "items": repository.list_categories(),
    }

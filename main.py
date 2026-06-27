from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query
from psycopg import OperationalError
from pydantic import BaseModel, Field

from db import get_service_repository, initialize_database
from parser import normalize_city
from scheduler import DailySyncScheduler
from sync import create_sync_service

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


def _parse_scheduler_cities() -> list[str]:
    raw_value = os.getenv("SYNC_CITIES", "astana")
    return [normalize_city(city) for city in raw_value.split(",") if city.strip()]


@asynccontextmanager
async def lifespan(app: FastAPI):
    repository = get_service_repository()
    service = create_sync_service(repository)
    database_ready = True
    scheduler = None

    try:
        initialize_database(repository)
    except OperationalError:
        database_ready = False
        logger.exception("Database initialization failed")
    else:
        scheduler = DailySyncScheduler(
            service=service, cities=_parse_scheduler_cities()
        )
        scheduler.start()

    app.state.repository = repository
    app.state.sync_service = service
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
        ],
    }


@app.post("/sync/{city}")
def sync_city(city: str):
    _require_database()
    count = app.state.sync_service.sync_city(city)
    return {
        "city": normalize_city(city),
        "processed_count": count,
        "status": "success",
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

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query
from psycopg import OperationalError

from db import get_service_repository, initialize_database
from parser import normalize_city
from scheduler import DailySyncScheduler
from sync import create_sync_service


@asynccontextmanager
async def lifespan(app: FastAPI):
    repository = get_service_repository()
    service = create_sync_service(repository)
    database_ready = True
    try:
        initialize_database(repository)
    except OperationalError:
        database_ready = False

    if database_ready:
        scheduler = DailySyncScheduler(service=service)
        scheduler.start()
    else:
        scheduler = None

    app.state.repository = repository
    app.state.sync_service = service
    app.state.scheduler = scheduler
    app.state.database_ready = database_ready
    yield
    if scheduler is not None:
        scheduler.stop()
    repository.close()


app = FastAPI(lifespan=lifespan)

@app.get("/")
def root():
    return {
        "message": "Ok"
    }


@app.get("/pricelist/{city}")
def get_pricelist(city: str, limit: int | None = Query(default=None, ge=1, le=1000)):
    if not getattr(app.state, "database_ready", True):
        raise HTTPException(
            status_code=503,
            detail="Database is not available",
        )

    repository = app.state.repository
    try:
        services = repository.list_services(city=city, limit=limit)
    except OperationalError as exc:
        raise HTTPException(
            status_code=503,
            detail="Database is not available",
        ) from exc


    if not services:
        raise HTTPException(
            status_code=404,
            detail=f"No cached services found for {city}",
        )

    return {
        "city": normalize_city(city),
        "count": len(services),
        "services": services,
    }
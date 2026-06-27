from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator, cast

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from catalog_seed import SERVICE_CATALOG_SEED
from parser import normalize_city

load_dotenv()


@dataclass(slots=True)
class ClinicRecord:
    source_name: str
    clinic_name: str
    city: str
    address: str | None
    phone: str | None
    working_hours: str | None
    source_url: str
    rating: float | None = None
    has_online_booking: bool = False
    latitude: float | None = None
    longitude: float | None = None


@dataclass(slots=True)
class ServiceRecord:
    city: str
    clinic_id: str
    source_name: str
    source_url: str
    title: str
    category: str | None
    service_name_norm: str | None
    catalog_id: str | None
    price_kzt: int | None
    duration_days: int | None
    currency: str
    href: str
    url: str
    raw_payload: dict[str, str | None]
    parsed_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class ServiceRepository:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        # prepare_threshold=None disables psycopg3 automatic prepared-statement
        # caching. Without this, pooled connections that execute the same query
        # repeatedly try to re-create the same named prepared statement on reuse,
        # which raises DuplicatePreparedStatement from the server.
        self._pool = ConnectionPool(
            dsn,
            min_size=1,
            max_size=5,
            kwargs={"row_factory": dict_row, "prepare_threshold": None},
        )

    @contextmanager
    def _connect(self) -> Iterator[psycopg.Connection[Any]]:
        with self._pool.connection() as connection:
            yield connection

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        if row is None:
            raise RuntimeError("Expected database row, got none")
        return {str(key): value for key, value in dict(row).items()}

    def initialize(self) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS clinics (
                    clinic_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    source_name TEXT NOT NULL,
                    clinic_name TEXT NOT NULL,
                    city TEXT NOT NULL,
                    address TEXT,
                    phone TEXT,
                    working_hours TEXT,
                    source_url TEXT NOT NULL,
                    rating NUMERIC,
                    has_online_booking BOOLEAN NOT NULL DEFAULT FALSE,
                    latitude DOUBLE PRECISION,
                    longitude DOUBLE PRECISION,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    CONSTRAINT uq_clinics_source_name_city_clinic_name UNIQUE (source_name, city, clinic_name)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS service_records (
                    id BIGSERIAL PRIMARY KEY,
                    source_name TEXT NOT NULL,
                    city TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    title TEXT NOT NULL,
                    category TEXT,
                    price_kzt NUMERIC,
                    duration_days INTEGER,
                    currency TEXT NOT NULL DEFAULT 'KZT',
                    href TEXT NOT NULL,
                    url TEXT NOT NULL,
                    raw_payload JSONB NOT NULL,
                    parsed_at TIMESTAMPTZ NOT NULL,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    clinic_id UUID,
                    service_public_id UUID NOT NULL DEFAULT gen_random_uuid(),
                    service_name_norm TEXT,
                    catalog_id UUID,
                    last_seen_at TIMESTAMPTZ,
                    stale_reason TEXT
                )
                """
            )
            for statement in [
                "ALTER TABLE service_records ADD COLUMN IF NOT EXISTS clinic_id UUID",
                "ALTER TABLE service_records ADD COLUMN IF NOT EXISTS service_public_id UUID",
                "ALTER TABLE service_records ADD COLUMN IF NOT EXISTS service_name_norm TEXT",
                "ALTER TABLE service_records ADD COLUMN IF NOT EXISTS catalog_id UUID",
                "ALTER TABLE service_records ADD COLUMN IF NOT EXISTS last_seen_at TIMESTAMPTZ",
                "ALTER TABLE service_records ADD COLUMN IF NOT EXISTS stale_reason TEXT",
                "UPDATE service_records SET service_public_id = gen_random_uuid() WHERE service_public_id IS NULL",
                "UPDATE service_records SET last_seen_at = parsed_at WHERE last_seen_at IS NULL",
                "ALTER TABLE service_records ALTER COLUMN service_public_id SET DEFAULT gen_random_uuid()",
            ]:
                cursor.execute(cast(Any, statement))

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS sync_runs (
                    id BIGSERIAL PRIMARY KEY,
                    source_name TEXT NOT NULL,
                    city TEXT NOT NULL,
                    started_at TIMESTAMPTZ NOT NULL,
                    finished_at TIMESTAMPTZ,
                    status TEXT NOT NULL,
                    processed_count INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT
                )
                """
            )
            cursor.execute(
                "ALTER TABLE sync_runs ADD COLUMN IF NOT EXISTS processed_count INTEGER NOT NULL DEFAULT 0"
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS raw_fetches (
                    id BIGSERIAL PRIMARY KEY,
                    source_name TEXT NOT NULL,
                    city TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    html_text TEXT NOT NULL,
                    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS service_catalog (
                    catalog_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    name TEXT NOT NULL UNIQUE,
                    synonyms TEXT[] NOT NULL DEFAULT '{}',
                    category TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS unmatched_queue (
                    id BIGSERIAL PRIMARY KEY,
                    source_name TEXT NOT NULL,
                    service_name_raw TEXT NOT NULL,
                    category TEXT,
                    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    occurrences INTEGER NOT NULL DEFAULT 1,
                    is_resolved BOOLEAN NOT NULL DEFAULT FALSE,
                    resolved_catalog_id UUID,
                    CONSTRAINT uq_unmatched_source_name_raw UNIQUE (source_name, service_name_raw)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS price_history (
                    id BIGSERIAL PRIMARY KEY,
                    service_public_id UUID NOT NULL,
                    clinic_id UUID,
                    price_kzt NUMERIC,
                    currency TEXT NOT NULL DEFAULT 'KZT',
                    duration_days INTEGER,
                    observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    source_name TEXT NOT NULL,
                    city TEXT NOT NULL,
                    href TEXT NOT NULL
                )
                """
            )

            for statement in [
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_service_records_source_name_city_href ON service_records (source_name, city, href)",
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_service_records_service_public_id ON service_records (service_public_id)",
                "CREATE INDEX IF NOT EXISTS ix_service_records_city_is_active ON service_records (city, is_active)",
                "CREATE INDEX IF NOT EXISTS ix_service_records_catalog_id ON service_records (catalog_id)",
                "CREATE INDEX IF NOT EXISTS ix_service_records_clinic_id ON service_records (clinic_id)",
                "CREATE INDEX IF NOT EXISTS ix_service_records_price_kzt ON service_records (price_kzt)",
                "CREATE INDEX IF NOT EXISTS ix_service_records_parsed_at ON service_records (parsed_at)",
                "CREATE INDEX IF NOT EXISTS ix_service_records_search_vector ON service_records USING GIN (to_tsvector('simple', coalesce(service_name_norm, '') || ' ' || coalesce(title, '')))",
                "CREATE INDEX IF NOT EXISTS ix_sync_runs_city_started_at ON sync_runs (city, started_at DESC)",
                "CREATE INDEX IF NOT EXISTS ix_raw_fetches_fetched_at ON raw_fetches (fetched_at DESC)",
                "CREATE INDEX IF NOT EXISTS ix_price_history_service_public_id_observed_at ON price_history (service_public_id, observed_at DESC)",
                "CREATE INDEX IF NOT EXISTS ix_unmatched_queue_is_resolved ON unmatched_queue (is_resolved, last_seen_at DESC)",
            ]:
                cursor.execute(cast(Any, statement))

            self._seed_catalog(cursor)
            self._initialize_iteka_tables(cursor)
            self._backfill_clinics(cursor)
            connection.commit()

    def _seed_catalog(self, cursor: Any) -> None:
        for entry in SERVICE_CATALOG_SEED:
            cursor.execute(
                """
                INSERT INTO service_catalog (name, synonyms, category)
                VALUES (%s, %s, %s)
                ON CONFLICT (name) DO UPDATE SET
                    synonyms = EXCLUDED.synonyms,
                    category = EXCLUDED.category
                """,
                (entry["name"], entry["synonyms"], entry["category"]),
            )

    def _backfill_clinics(self, cursor: Any) -> None:
        cursor.execute(
            """
            INSERT INTO clinics (source_name, clinic_name, city, source_url, updated_at)
            SELECT DISTINCT
                sr.source_name,
                CASE
                    WHEN sr.source_name = 'kdlolymp' THEN 'KDL Olymp'
                    ELSE initcap(replace(sr.source_name, '-', ' '))
                END,
                sr.city,
                sr.source_url,
                NOW()
            FROM service_records sr
            WHERE sr.clinic_id IS NULL
            ON CONFLICT (source_name, city, clinic_name) DO NOTHING
            """
        )
        cursor.execute(
            """
            UPDATE service_records sr
            SET clinic_id = c.clinic_id
            FROM clinics c
            WHERE sr.clinic_id IS NULL
              AND sr.source_name = c.source_name
              AND sr.city = c.city
            """
        )

    def ping(self) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT 1")

    def close(self) -> None:
        self._pool.close()

    def ensure_clinic(self, clinic: ClinicRecord) -> str:
        payload = asdict(clinic)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO clinics (
                    source_name, clinic_name, city, address, phone, working_hours, source_url,
                    rating, has_online_booking, latitude, longitude, updated_at
                )
                VALUES (
                    %(source_name)s, %(clinic_name)s, %(city)s, %(address)s, %(phone)s,
                    %(working_hours)s, %(source_url)s, %(rating)s, %(has_online_booking)s,
                    %(latitude)s, %(longitude)s, NOW()
                )
                ON CONFLICT (source_name, city, clinic_name)
                DO UPDATE SET
                    address = EXCLUDED.address,
                    phone = EXCLUDED.phone,
                    working_hours = EXCLUDED.working_hours,
                    source_url = EXCLUDED.source_url,
                    rating = EXCLUDED.rating,
                    has_online_booking = EXCLUDED.has_online_booking,
                    latitude = EXCLUDED.latitude,
                    longitude = EXCLUDED.longitude,
                    updated_at = NOW()
                RETURNING clinic_id
                """,
                payload,
            )
            clinic_row = self._row_to_dict(cursor.fetchone())
            connection.commit()
        return str(clinic_row["clinic_id"])

    def save_raw_fetch(
        self, source_name: str, city: str, source_url: str, html_text: str
    ) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO raw_fetches (source_name, city, source_url, html_text) VALUES (%s, %s, %s, %s)",
                (source_name, city, source_url, html_text),
            )
            connection.commit()

    def purge_old_raw_fetches(self, retention_days: int = 90) -> int:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM raw_fetches WHERE fetched_at < NOW() - (%s * INTERVAL '1 day') RETURNING id",
                (retention_days,),
            )
            deleted = cursor.rowcount
            connection.commit()
        return deleted

    def get_catalog_candidates(self) -> list[dict[str, Any]]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT catalog_id, name, synonyms, category FROM service_catalog ORDER BY name"
            )
            rows = cursor.fetchall()
        return [self._row_to_dict(row) for row in rows]

    def create_catalog_entry(
        self, name: str, synonyms: list[str], category: str
    ) -> dict[str, Any]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO service_catalog (name, synonyms, category)
                VALUES (%s, %s, %s)
                ON CONFLICT (name) DO UPDATE SET
                    synonyms = EXCLUDED.synonyms,
                    category = EXCLUDED.category
                RETURNING catalog_id, name, synonyms, category, created_at
                """,
                (name, synonyms, category),
            )
            row = self._row_to_dict(cursor.fetchone())
            connection.commit()
        return row

    def get_catalog_entry(self, catalog_id: str) -> dict[str, Any] | None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT catalog_id, name, synonyms, category FROM service_catalog WHERE catalog_id = %s",
                (catalog_id,),
            )
            row = cursor.fetchone()
        return self._row_to_dict(row) if row is not None else None

    def touch_unmatched(
        self, source_name: str, service_name_raw: str, category: str | None
    ) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO unmatched_queue (source_name, service_name_raw, category)
                VALUES (%s, %s, %s)
                ON CONFLICT (source_name, service_name_raw)
                DO UPDATE SET
                    category = EXCLUDED.category,
                    last_seen_at = NOW(),
                    occurrences = unmatched_queue.occurrences + 1,
                    is_resolved = FALSE
                """,
                (source_name, service_name_raw, category),
            )
            connection.commit()

    def upsert_services(self, records: list[ServiceRecord]) -> None:
        if not records:
            return

        source_name = records[0].source_name
        city = records[0].city
        current_hrefs = [record.href for record in records]

        with self._connect() as connection, connection.cursor() as cursor:
            for record in records:
                existing = self._get_existing_service(
                    cursor, record.source_name, record.city, record.href
                )
                cursor.execute(
                    """
                    INSERT INTO service_records (
                        source_name, city, source_url, title, category, price_kzt, duration_days,
                        currency, href, url, raw_payload, parsed_at, is_active, clinic_id,
                        service_name_norm, catalog_id, last_seen_at, stale_reason
                    )
                    VALUES (
                        %(source_name)s, %(city)s, %(source_url)s, %(title)s, %(category)s, %(price_kzt)s,
                        %(duration_days)s, %(currency)s, %(href)s, %(url)s, %(raw_payload)s,
                        %(parsed_at)s, TRUE, %(clinic_id)s, %(service_name_norm)s, %(catalog_id)s,
                        %(parsed_at)s, NULL
                    )
                    ON CONFLICT (source_name, city, href)
                    DO UPDATE SET
                        source_url = EXCLUDED.source_url,
                        title = EXCLUDED.title,
                        category = EXCLUDED.category,
                        price_kzt = EXCLUDED.price_kzt,
                        duration_days = EXCLUDED.duration_days,
                        currency = EXCLUDED.currency,
                        url = EXCLUDED.url,
                        raw_payload = EXCLUDED.raw_payload,
                        parsed_at = EXCLUDED.parsed_at,
                        is_active = TRUE,
                        clinic_id = EXCLUDED.clinic_id,
                        service_name_norm = EXCLUDED.service_name_norm,
                        catalog_id = EXCLUDED.catalog_id,
                        last_seen_at = EXCLUDED.last_seen_at,
                        stale_reason = NULL
                    RETURNING service_public_id
                    """,
                    {**asdict(record), "raw_payload": Jsonb(record.raw_payload)},
                )
                service_row = self._row_to_dict(cursor.fetchone())
                service_public_id = str(service_row["service_public_id"])
                history_exists = self._price_history_exists(cursor, service_public_id)
                if self._price_changed(existing, record) or not history_exists:
                    cursor.execute(
                        """
                        INSERT INTO price_history (
                            service_public_id, clinic_id, price_kzt, currency, duration_days,
                            observed_at, source_name, city, href
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            service_public_id,
                            record.clinic_id,
                            record.price_kzt,
                            record.currency,
                            record.duration_days,
                            record.parsed_at,
                            record.source_name,
                            record.city,
                            record.href,
                        ),
                    )

            if current_hrefs:
                cursor.execute(
                    """
                    UPDATE service_records
                    SET is_active = FALSE,
                        stale_reason = 'missing_from_last_sync'
                    WHERE source_name = %s
                      AND city = %s
                      AND is_active = TRUE
                      AND NOT (href = ANY(%s))
                    """,
                    (source_name, city, current_hrefs),
                )
            connection.commit()

    def _get_existing_service(
        self, cursor: Any, source_name: str, city: str, href: str
    ) -> dict[str, Any] | None:
        cursor.execute(
            "SELECT service_public_id, price_kzt, duration_days, currency, is_active FROM service_records WHERE source_name = %s AND city = %s AND href = %s",
            (source_name, city, href),
        )
        row = cursor.fetchone()
        return self._row_to_dict(row) if row is not None else None

    def _price_history_exists(self, cursor: Any, service_public_id: str) -> bool:
        cursor.execute(
            "SELECT 1 AS exists_flag FROM price_history WHERE service_public_id = %s LIMIT 1",
            (service_public_id,),
        )
        return cursor.fetchone() is not None

    def _price_changed(
        self, existing: dict[str, Any] | None, record: ServiceRecord
    ) -> bool:
        if existing is None:
            return True
        return any(
            [
                existing.get("price_kzt") != record.price_kzt,
                existing.get("duration_days") != record.duration_days,
                existing.get("currency") != record.currency,
                existing.get("is_active") is not True,
            ]
        )

    def log_sync_start(self, source_name: str, city: str) -> int:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO sync_runs (source_name, city, started_at, status) VALUES (%s, %s, NOW(), 'running') RETURNING id",
                (source_name, city),
            )
            row = self._row_to_dict(cursor.fetchone())
            connection.commit()
        return int(row["id"])

    def log_sync_finish(
        self,
        run_id: int,
        status: str,
        error_message: str | None = None,
        processed_count: int = 0,
    ) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "UPDATE sync_runs SET finished_at = NOW(), status = %s, processed_count = %s, error_message = %s WHERE id = %s",
                (status, processed_count, error_message, run_id),
            )
            connection.commit()

    def list_services(
        self, city: str, limit: int | None = None
    ) -> list[dict[str, Any]]:
        result = self.search_services(city=city, limit=limit, offset=0)
        return result["items"]

    def search_services(
        self,
        q: str | None = None,
        city: str | None = None,
        category: str | None = None,
        min_price: int | None = None,
        max_price: int | None = None,
        rating_min: float | None = None,
        has_online_booking: bool | None = None,
        sort_by: str = "price_asc",
        limit: int | None = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        joins = [
            "LEFT JOIN clinics c ON c.clinic_id = sr.clinic_id",
            "LEFT JOIN service_catalog sc ON sc.catalog_id = sr.catalog_id",
        ]
        where_clauses = [
            "sr.is_active = TRUE",
            "sr.parsed_at >= NOW() - INTERVAL '30 days'",
        ]
        params: list[Any] = []

        if city:
            where_clauses.append("sr.city = %s")
            params.append(normalize_city(city))
        if category:
            where_clauses.append("COALESCE(sc.category, sr.category) = %s")
            params.append(category)
        if min_price is not None:
            where_clauses.append("sr.price_kzt >= %s")
            params.append(min_price)
        if max_price is not None:
            where_clauses.append("sr.price_kzt <= %s")
            params.append(max_price)
        if rating_min is not None:
            where_clauses.append("COALESCE(c.rating, 0) >= %s")
            params.append(rating_min)
        if has_online_booking is not None:
            where_clauses.append("COALESCE(c.has_online_booking, FALSE) = %s")
            params.append(has_online_booking)
        if q:
            where_clauses.append(
                "(to_tsvector('simple', coalesce(sr.service_name_norm, '') || ' ' || coalesce(sr.title, '')) @@ plainto_tsquery('simple', %s) OR sr.title ILIKE %s OR COALESCE(sr.service_name_norm, '') ILIKE %s OR COALESCE(c.clinic_name, '') ILIKE %s)"
            )
            params.extend([q, f"%{q}%", f"%{q}%", f"%{q}%"])

        order_by = {
            "price_asc": "sr.price_kzt ASC NULLS LAST, sr.parsed_at DESC",
            "price_desc": "sr.price_kzt DESC NULLS LAST, sr.parsed_at DESC",
            "updated_at": "sr.parsed_at DESC, sr.price_kzt ASC NULLS LAST",
            "updated_at_asc": "sr.parsed_at ASC, sr.price_kzt ASC NULLS LAST",
        }.get(sort_by, "sr.price_kzt ASC NULLS LAST, sr.parsed_at DESC")

        from_clause = f" FROM service_records sr {' '.join(joins)} WHERE {' AND '.join(where_clauses)}"
        count_query = cast(Any, "SELECT COUNT(*) AS total" + from_clause)
        data_query = cast(
            Any,
            "SELECT sr.service_public_id AS service_id, c.clinic_id, c.clinic_name, sr.city, c.address, c.phone, c.working_hours, c.source_url AS clinic_source_url, c.rating, c.has_online_booking, c.latitude, c.longitude, sr.source_name, sr.source_url, sr.title AS service_name_raw, COALESCE(sr.service_name_norm, sc.name) AS service_name_norm, COALESCE(sc.category, sr.category) AS category, sr.price_kzt, sr.currency, sr.duration_days, sr.href, sr.url, sr.parsed_at, sr.is_active"
            + from_clause
            + f" ORDER BY {order_by}"
            + (" LIMIT %s OFFSET %s" if limit is not None else ""),
        )

        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(count_query, params)
            count_row = self._row_to_dict(cursor.fetchone())
            total = int(count_row["total"])
            data_params = [*params, limit, offset] if limit is not None else params
            cursor.execute(data_query, data_params)
            rows = cursor.fetchall()

        return {
            "total": total,
            "limit": limit if limit is not None else total,
            "offset": offset,
            "items": [self._row_to_dict(row) for row in rows],
        }

    def list_catalog(
        self, q: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        query = "SELECT catalog_id, name, synonyms, category FROM service_catalog"
        params: list[Any] = []
        if q:
            query += " WHERE name ILIKE %s OR EXISTS (SELECT 1 FROM unnest(synonyms) synonym WHERE synonym ILIKE %s)"
            params.extend([f"%{q}%", f"%{q}%"])
        query += " ORDER BY name LIMIT %s"
        params.append(limit)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(cast(Any, query), params)
            rows = cursor.fetchall()
        return [self._row_to_dict(row) for row in rows]

    def list_unmatched(
        self, limit: int = 100, unresolved_only: bool = True
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM unmatched_queue"
        params: list[Any] = []
        if unresolved_only:
            query += " WHERE is_resolved = FALSE"
        query += " ORDER BY last_seen_at DESC LIMIT %s"
        params.append(limit)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(cast(Any, query), params)
            rows = cursor.fetchall()
        return [self._row_to_dict(row) for row in rows]

    def resolve_unmatched(self, unmatched_id: int, catalog_id: str) -> dict[str, Any]:
        catalog_entry = self.get_catalog_entry(catalog_id)
        if catalog_entry is None:
            raise ValueError("Catalog entry not found")

        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT * FROM unmatched_queue WHERE id = %s", (unmatched_id,)
            )
            unmatched_row = cursor.fetchone()
            if unmatched_row is None:
                raise ValueError("Unmatched item not found")
            unmatched = self._row_to_dict(unmatched_row)

            raw_name = str(unmatched["service_name_raw"])
            source_name = str(unmatched["source_name"])
            cursor.execute(
                "UPDATE service_records SET catalog_id = %s, service_name_norm = %s, category = %s WHERE source_name = %s AND title = %s",
                (
                    catalog_id,
                    catalog_entry["name"],
                    catalog_entry["category"],
                    source_name,
                    raw_name,
                ),
            )
            cursor.execute(
                "UPDATE unmatched_queue SET is_resolved = TRUE, resolved_catalog_id = %s, last_seen_at = NOW() WHERE id = %s RETURNING *",
                (catalog_id, unmatched_id),
            )
            resolved = self._row_to_dict(cursor.fetchone())
            connection.commit()
        return resolved

    def list_clinics(
        self, city: str | None = None, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        where = []
        params: list[Any] = []
        if city:
            where.append("c.city = %s")
            params.append(normalize_city(city))
        where_clause = f" WHERE {' AND '.join(where)}" if where else ""

        count_query = cast(
            Any, "SELECT COUNT(*) AS total FROM clinics c" + where_clause
        )
        data_query = cast(
            Any,
            "SELECT c.*, COUNT(sr.id) FILTER (WHERE sr.is_active = TRUE AND sr.parsed_at >= NOW() - INTERVAL '30 days') AS active_services_count, MIN(sr.price_kzt) FILTER (WHERE sr.is_active = TRUE AND sr.parsed_at >= NOW() - INTERVAL '30 days') AS min_price_kzt, MAX(sr.parsed_at) AS last_parsed_at FROM clinics c LEFT JOIN service_records sr ON sr.clinic_id = c.clinic_id"
            + where_clause
            + " GROUP BY c.clinic_id ORDER BY c.city, c.clinic_name LIMIT %s OFFSET %s",
        )

        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(count_query, params)
            count_row = self._row_to_dict(cursor.fetchone())
            total = int(count_row["total"])
            cursor.execute(data_query, [*params, limit, offset])
            rows = cursor.fetchall()
        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "items": [self._row_to_dict(row) for row in rows],
        }

    def get_clinic(self, clinic_id: str) -> dict[str, Any] | None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT * FROM clinics WHERE clinic_id = %s", (clinic_id,))
            clinic_row = cursor.fetchone()
            if clinic_row is None:
                return None
            clinic = self._row_to_dict(clinic_row)
            cursor.execute(
                """
                SELECT sr.service_public_id AS service_id, sr.title AS service_name_raw,
                       COALESCE(sr.service_name_norm, sc.name) AS service_name_norm,
                       COALESCE(sc.category, sr.category) AS category,
                       sr.price_kzt, sr.currency, sr.duration_days, sr.source_url, sr.url,
                       sr.parsed_at, sr.is_active
                FROM service_records sr
                LEFT JOIN service_catalog sc ON sc.catalog_id = sr.catalog_id
                WHERE sr.clinic_id = %s
                  AND sr.is_active = TRUE
                  AND sr.parsed_at >= NOW() - INTERVAL '30 days'
                ORDER BY COALESCE(sr.service_name_norm, sr.title)
                """,
                (clinic_id,),
            )
            services = cursor.fetchall()
        return {**clinic, "services": [self._row_to_dict(row) for row in services]}

    def get_service_history(self, service_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT service_public_id AS service_id, clinic_id, price_kzt, currency, duration_days, observed_at, source_name, city, href FROM price_history WHERE service_public_id = %s ORDER BY observed_at DESC",
                (service_id,),
            )
            rows = cursor.fetchall()
        return [self._row_to_dict(row) for row in rows]

    def compare_clinics(
        self, clinic_ids: list[str], q: str | None = None
    ) -> list[dict[str, Any]]:
        if not clinic_ids:
            return []

        where_clauses = [
            "sr.clinic_id = ANY(%s)",
            "sr.is_active = TRUE",
            "sr.parsed_at >= NOW() - INTERVAL '30 days'",
        ]
        params: list[Any] = [clinic_ids]
        if q:
            where_clauses.append(
                "(sr.title ILIKE %s OR COALESCE(sr.service_name_norm, '') ILIKE %s)"
            )
            params.extend([f"%{q}%", f"%{q}%"])

        query = cast(
            Any,
            "SELECT c.clinic_id, c.clinic_name, COALESCE(sr.service_name_norm, sr.title) AS compare_key, sr.service_public_id AS service_id, sr.title AS service_name_raw, sr.service_name_norm, sr.price_kzt, sr.currency, sr.duration_days, sr.parsed_at FROM service_records sr JOIN clinics c ON c.clinic_id = sr.clinic_id WHERE "
            + " AND ".join(where_clauses)
            + " ORDER BY compare_key, sr.price_kzt ASC NULLS LAST",
        )
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(query, params)
            rows = cursor.fetchall()
        return [self._row_to_dict(row) for row in rows]

    def list_clinic_markers(self, city: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT clinic_id, clinic_name, city, address, phone, working_hours, latitude, longitude, rating, has_online_booking, source_url FROM clinics"
        params: list[Any] = []
        if city:
            query += " WHERE city = %s"
            params.append(normalize_city(city))
        query += " ORDER BY clinic_name"
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(cast(Any, query), params)
            rows = cursor.fetchall()
        return [self._row_to_dict(row) for row in rows]

    def list_cities(self) -> list[str]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT DISTINCT city FROM clinics ORDER BY city")
            rows = cursor.fetchall()
        return [str(self._row_to_dict(row)["city"]) for row in rows]

    def list_categories(self) -> list[str]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT DISTINCT category FROM (SELECT category FROM service_catalog UNION SELECT category FROM service_records WHERE category IS NOT NULL) categories WHERE category IS NOT NULL ORDER BY category"
            )
            rows = cursor.fetchall()
        return [str(self._row_to_dict(row)["category"]) for row in rows]

    def list_sync_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT id, source_name, city, started_at, finished_at, status, processed_count, error_message FROM sync_runs ORDER BY started_at DESC LIMIT %s",
                (limit,),
            )
            rows = cursor.fetchall()
        return [self._row_to_dict(row) for row in rows]

    # ------------------------------------------------------------------
    # i-teka.kz — drugs & pharmacies
    # ------------------------------------------------------------------

    def _initialize_iteka_tables(self, cursor: Any) -> None:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS iteka_drugs (
                slug TEXT NOT NULL,
                city TEXT NOT NULL,
                drug_id TEXT,
                name TEXT NOT NULL,
                image_url TEXT,
                prescription_required BOOLEAN NOT NULL DEFAULT FALSE,
                pharmacy_count INTEGER,
                characteristics JSONB NOT NULL DEFAULT '{}',
                source_url TEXT NOT NULL,
                parsed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                detail_fetched_at TIMESTAMPTZ,
                PRIMARY KEY (slug, city)
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS iteka_pharmacies (
                pharmacy_id TEXT NOT NULL,
                city TEXT NOT NULL,
                name TEXT NOT NULL,
                href TEXT NOT NULL,
                url TEXT NOT NULL,
                address TEXT,
                latitude DOUBLE PRECISION,
                longitude DOUBLE PRECISION,
                phones TEXT[] NOT NULL DEFAULT '{}',
                is_crown BOOLEAN NOT NULL DEFAULT FALSE,
                has_delivery BOOLEAN NOT NULL DEFAULT FALSE,
                delivery_description TEXT,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (pharmacy_id, city)
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS iteka_drug_offers (
                id BIGSERIAL PRIMARY KEY,
                drug_slug TEXT NOT NULL,
                pharmacy_id TEXT NOT NULL,
                city TEXT NOT NULL,
                price_kzt NUMERIC,
                is_open BOOLEAN,
                has_kaspi_red BOOLEAN NOT NULL DEFAULT FALSE,
                updated_label TEXT,
                parsed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (drug_slug, pharmacy_id, city)
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS iteka_drug_price_history (
                id BIGSERIAL PRIMARY KEY,
                drug_slug TEXT NOT NULL,
                city TEXT NOT NULL,
                pharmacy_id TEXT,
                price_kzt NUMERIC,
                observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        for statement in [
            "CREATE INDEX IF NOT EXISTS ix_iteka_drugs_city ON iteka_drugs (city, is_active)",
            "CREATE INDEX IF NOT EXISTS ix_iteka_drugs_name ON iteka_drugs USING GIN (to_tsvector('simple', name))",
            "CREATE INDEX IF NOT EXISTS ix_iteka_pharmacies_city ON iteka_pharmacies (city)",
            "CREATE INDEX IF NOT EXISTS ix_iteka_drug_offers_drug_slug_city ON iteka_drug_offers (drug_slug, city)",
            "CREATE INDEX IF NOT EXISTS ix_iteka_drug_offers_price ON iteka_drug_offers (price_kzt)",
            "CREATE INDEX IF NOT EXISTS ix_iteka_drug_price_history_slug ON iteka_drug_price_history (drug_slug, city, observed_at DESC)",
            # Миграция: добавляем колонку если её ещё нет
            "ALTER TABLE iteka_drugs ADD COLUMN IF NOT EXISTS detail_fetched_at TIMESTAMPTZ",
        ]:
            cursor.execute(cast(Any, statement))

    def upsert_iteka_drugs(self, drugs: list[dict[str, Any]]) -> None:
        """Upsert список лекарств из i-teka.kz."""
        if not drugs:
            return
        # Сортировка по PK гарантирует единый порядок блокировки строк
        # и устраняет deadlock при параллельных транзакциях.
        sorted_drugs = sorted(
            drugs, key=lambda d: (str(d.get("slug", "")), str(d.get("city", "")))
        )
        with self._connect() as connection, connection.cursor() as cursor:
            for drug in sorted_drugs:
                cursor.execute(
                    """
                    INSERT INTO iteka_drugs (
                        slug, city, drug_id, name, image_url,
                        prescription_required, pharmacy_count, characteristics,
                        source_url, parsed_at, detail_fetched_at
                    )
                    VALUES (
                        %(slug)s, %(city)s, %(drug_id)s, %(name)s, %(image_url)s,
                        %(prescription_required)s, %(pharmacy_count)s, %(characteristics)s,
                        %(source_url)s, %(parsed_at)s, %(detail_fetched_at)s
                    )
                    ON CONFLICT (slug, city) DO UPDATE SET
                        drug_id = EXCLUDED.drug_id,
                        name = EXCLUDED.name,
                        image_url = EXCLUDED.image_url,
                        prescription_required = EXCLUDED.prescription_required,
                        pharmacy_count = EXCLUDED.pharmacy_count,
                        characteristics = EXCLUDED.characteristics,
                        source_url = EXCLUDED.source_url,
                        parsed_at = EXCLUDED.parsed_at,
                        is_active = TRUE,
                        detail_fetched_at = CASE
                            WHEN EXCLUDED.detail_fetched_at IS NOT NULL
                            THEN EXCLUDED.detail_fetched_at
                            ELSE iteka_drugs.detail_fetched_at
                        END
                    """,
                    {
                        **drug,
                        "characteristics": Jsonb(drug.get("characteristics") or {}),
                        "detail_fetched_at": drug.get("detail_fetched_at"),
                    },
                )
            connection.commit()

    def upsert_iteka_pharmacies(self, pharmacies: list[dict[str, Any]]) -> None:
        """Upsert аптек из i-teka.kz."""
        if not pharmacies:
            return
        with self._connect() as connection, connection.cursor() as cursor:
            for pharmacy in pharmacies:
                cursor.execute(
                    """
                    INSERT INTO iteka_pharmacies (
                        pharmacy_id, city, name, href, url, address,
                        latitude, longitude, phones, is_crown,
                        has_delivery, delivery_description
                    )
                    VALUES (
                        %(pharmacy_id)s, %(city)s, %(name)s, %(href)s, %(url)s, %(address)s,
                        %(latitude)s, %(longitude)s, %(phones)s, %(is_crown)s,
                        %(has_delivery)s, %(delivery_description)s
                    )
                    ON CONFLICT (pharmacy_id, city) DO UPDATE SET
                        name = EXCLUDED.name,
                        href = EXCLUDED.href,
                        url = EXCLUDED.url,
                        address = EXCLUDED.address,
                        latitude = EXCLUDED.latitude,
                        longitude = EXCLUDED.longitude,
                        phones = EXCLUDED.phones,
                        is_crown = EXCLUDED.is_crown,
                        has_delivery = EXCLUDED.has_delivery,
                        delivery_description = EXCLUDED.delivery_description,
                        updated_at = NOW()
                    """,
                    pharmacy,
                )
            connection.commit()

    def upsert_iteka_drug_offers(self, offers: list[dict[str, Any]]) -> None:
        """Upsert предложений (цена аптеки на лекарство) из i-teka.kz."""
        if not offers:
            return
        sorted_offers = sorted(
            offers,
            key=lambda o: (
                str(o.get("drug_slug", "")),
                str(o.get("pharmacy_id", "")),
                str(o.get("city", "")),
            ),
        )
        with self._connect() as connection, connection.cursor() as cursor:
            for offer in sorted_offers:
                cursor.execute(
                    """
                    INSERT INTO iteka_drug_offers (
                        drug_slug, pharmacy_id, city, price_kzt, is_open,
                        has_kaspi_red, updated_label, parsed_at
                    )
                    VALUES (
                        %(drug_slug)s, %(pharmacy_id)s, %(city)s, %(price_kzt)s, %(is_open)s,
                        %(has_kaspi_red)s, %(updated_label)s, %(parsed_at)s
                    )
                    ON CONFLICT (drug_slug, pharmacy_id, city) DO UPDATE SET
                        price_kzt = EXCLUDED.price_kzt,
                        is_open = EXCLUDED.is_open,
                        has_kaspi_red = EXCLUDED.has_kaspi_red,
                        updated_label = EXCLUDED.updated_label,
                        parsed_at = EXCLUDED.parsed_at
                    """,
                    offer,
                )
            connection.commit()

    def save_iteka_price_history(self, points: list[dict[str, Any]]) -> None:
        """Вставка точек истории цен (не upsert)."""
        if not points:
            return
        with self._connect() as connection, connection.cursor() as cursor:
            for point in points:
                cursor.execute(
                    """
                    INSERT INTO iteka_drug_price_history (
                        drug_slug, city, pharmacy_id, price_kzt, observed_at
                    )
                    VALUES (
                        %(drug_slug)s, %(city)s, %(pharmacy_id)s, %(price_kzt)s, %(observed_at)s
                    )
                    """,
                    point,
                )
            connection.commit()

    def list_iteka_drugs(
        self,
        city: str,
        q: str | None = None,
        prescription: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Возвращает {total, limit, offset, items} с поиском и фильтрацией."""
        where_clauses = ["city = %s", "is_active = TRUE"]
        params: list[Any] = [city]

        if q:
            where_clauses.append("name ILIKE %s")
            params.append(f"%{q}%")
        if prescription is not None:
            where_clauses.append("prescription_required = %s")
            params.append(prescription)

        where = " AND ".join(where_clauses)
        count_query = cast(
            Any, f"SELECT COUNT(*) AS total FROM iteka_drugs WHERE {where}"
        )
        data_query = cast(
            Any,
            f"SELECT drug_id, slug, name, city, image_url, prescription_required, "
            f"pharmacy_count, parsed_at, is_active "
            f"FROM iteka_drugs WHERE {where} ORDER BY name ASC LIMIT %s OFFSET %s",
        )

        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(count_query, params)
            total = int(self._row_to_dict(cursor.fetchone())["total"])
            cursor.execute(data_query, [*params, limit, offset])
            rows = cursor.fetchall()

        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "items": [self._row_to_dict(row) for row in rows],
        }

    def get_iteka_drug(self, slug: str, city: str) -> dict[str, Any] | None:
        """Возвращает лекарство со всеми полями включая characteristics."""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT slug, city, drug_id, name, image_url, prescription_required,
                       pharmacy_count, characteristics, source_url, parsed_at, is_active
                FROM iteka_drugs
                WHERE slug = %s AND city = %s AND is_active = TRUE
                """,
                (slug, city),
            )
            row = cursor.fetchone()
        if row is None:
            return None
        return self._row_to_dict(row)

    def get_iteka_drug_pharmacies(
        self,
        slug: str,
        city: str,
        sort_by: str = "price_asc",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Возвращает {total, limit, offset, items} с аптеками и ценами по лекарству."""
        order_by = {
            "price_asc": "o.price_kzt ASC NULLS LAST",
            "price_desc": "o.price_kzt DESC NULLS LAST",
            "updated_at": "p.updated_at DESC",
        }.get(sort_by, "o.price_kzt ASC NULLS LAST")

        base = (
            " FROM iteka_drug_offers o"
            " JOIN iteka_pharmacies p ON p.pharmacy_id = o.pharmacy_id AND p.city = o.city"
            " WHERE o.drug_slug = %s AND o.city = %s"
        )
        count_query = cast(Any, "SELECT COUNT(*) AS total" + base)
        data_query = cast(
            Any,
            "SELECT p.pharmacy_id, p.name, p.href, p.url, p.address, p.latitude, p.longitude,"
            " p.phones, p.is_crown, p.has_delivery, p.delivery_description,"
            " o.is_open, o.has_kaspi_red, o.price_kzt, o.updated_label, o.parsed_at"
            + base
            + f" ORDER BY {order_by} LIMIT %s OFFSET %s",
        )

        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(count_query, (slug, city))
            total = int(self._row_to_dict(cursor.fetchone())["total"])
            cursor.execute(data_query, (slug, city, limit, offset))
            rows = cursor.fetchall()

        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "items": [self._row_to_dict(row) for row in rows],
        }

    def get_iteka_drug_price_history(
        self, slug: str, city: str
    ) -> list[dict[str, Any]]:
        """Возвращает историю цен по лекарству (все аптеки), ORDER BY observed_at DESC."""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, drug_slug, city, pharmacy_id, price_kzt, observed_at
                FROM iteka_drug_price_history
                WHERE drug_slug = %s AND city = %s
                ORDER BY observed_at DESC
                """,
                (slug, city),
            )
            rows = cursor.fetchall()
        return [self._row_to_dict(row) for row in rows]

    def has_iteka_drug_offers(
        self, slug: str, city: str, max_age_hours: int = 24
    ) -> bool:
        """True если есть хотя бы одно актуальное предложение по этому лекарству."""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT 1 FROM iteka_drug_offers
                WHERE drug_slug = %s AND city = %s
                  AND parsed_at >= NOW() - (%s * INTERVAL '1 hour')
                LIMIT 1
                """,
                (slug, city, max_age_hours),
            )
            return cursor.fetchone() is not None

    def deactivate_missing_iteka_drugs(
        self, city: str, active_slugs: list[str]
    ) -> None:
        """Ставит is_active=FALSE для лекарств города, которых нет в active_slugs."""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE iteka_drugs
                SET is_active = FALSE
                WHERE city = %s
                  AND is_active = TRUE
                  AND NOT (slug = ANY(%s))
                """,
                (city, active_slugs),
            )
            connection.commit()


def get_service_repository() -> ServiceRepository:
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise RuntimeError("DATABASE_URL is not set")
    return ServiceRepository(dsn)


def initialize_database(repository: ServiceRepository) -> None:
    repository.initialize()

from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from dotenv import load_dotenv

from parser import normalize_city


load_dotenv()


@dataclass(slots=True)
class ServiceRecord:
	city: str
	source_url: str
	title: str
	category: str | None
	price_kzt: int | None
	duration_days: int | None
	currency: str
	href: str
	url: str
	raw_payload: dict[str, str | None]
	source_name: str = "kdlolymp"
	parsed_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class ServiceRepository:
	def __init__(self, dsn: str) -> None:
		self._dsn = dsn
		self._pool = ConnectionPool(
			dsn,
			min_size=1,
			max_size=5,
			kwargs={"row_factory": dict_row},
		)

	@contextmanager
	def _connect(self) -> Iterator[psycopg.Connection]:
		with self._pool.connection() as connection:
			yield connection

	def initialize(self) -> None:
		with self._connect() as connection, connection.cursor() as cursor:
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
					CONSTRAINT uq_service_records_source_name_city_href UNIQUE (source_name, city, href)
				)
				"""
			)
			cursor.execute(
				"""
				CREATE UNIQUE INDEX IF NOT EXISTS ux_service_records_source_name_city_href
				ON service_records (source_name, city, href)
				"""
			)
			cursor.execute(
				"""
				CREATE INDEX IF NOT EXISTS ix_service_records_city_is_active
				ON service_records (city, is_active)
				"""
			)
			cursor.execute(
				"""
				CREATE TABLE IF NOT EXISTS sync_runs (
					id BIGSERIAL PRIMARY KEY,
					source_name TEXT NOT NULL,
					city TEXT NOT NULL,
					started_at TIMESTAMPTZ NOT NULL,
					finished_at TIMESTAMPTZ,
					status TEXT NOT NULL,
					error_message TEXT
				)
				"""
			)
			cursor.execute(
				"""
				CREATE INDEX IF NOT EXISTS ix_sync_runs_city_started_at
				ON sync_runs (city, started_at)
				"""
			)
			connection.commit()

	def ping(self) -> None:
		with self._connect() as connection, connection.cursor() as cursor:
			cursor.execute("SELECT 1")

	def close(self) -> None:
		self._pool.close()

	def upsert_services(self, records: list[ServiceRecord]) -> None:
		if not records:
			return

		with self._connect() as connection, connection.cursor() as cursor:
			for record in records:
				cursor.execute(
					"""
					INSERT INTO service_records (
						source_name, city, source_url, title, category, price_kzt, duration_days,
						currency, href, url, raw_payload, parsed_at, is_active
					)
					VALUES (
						%(source_name)s, %(city)s, %(source_url)s, %(title)s, %(category)s, %(price_kzt)s, %(duration_days)s,
						%(currency)s, %(href)s, %(url)s, %(raw_payload)s, %(parsed_at)s, TRUE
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
						is_active = TRUE
					""",
					{
						**asdict(record),
						"raw_payload": Jsonb(record.raw_payload),
					},
				)
			connection.commit()

	def log_sync_start(self, source_name: str, city: str) -> int:
		with self._connect() as connection, connection.cursor() as cursor:
			cursor.execute(
				"""
				INSERT INTO sync_runs (source_name, city, started_at, status)
				VALUES (%s, %s, NOW(), 'running')
				RETURNING id
				""",
				(source_name, city),
			)
			run_id = cursor.fetchone()["id"]
			connection.commit()
			return int(run_id)

	def log_sync_finish(self, run_id: int, status: str, error_message: str | None = None) -> None:
		with self._connect() as connection, connection.cursor() as cursor:
			cursor.execute(
				"""
				UPDATE sync_runs
				SET finished_at = NOW(), status = %s, error_message = %s
				WHERE id = %s
				""",
				(status, error_message, run_id),
			)
			connection.commit()

	def list_services(self, city: str, limit: int | None = None) -> list[dict[str, object]]:
		normalized_city = normalize_city(city)
		query = """
			SELECT
				id AS service_id,
				source_name,
				source_url,
				city,
				title AS service_name_raw,
				category,
				price_kzt,
				duration_days,
				currency,
				href,
				url,
				parsed_at,
				is_active
			FROM service_records
			WHERE city = %s AND is_active = TRUE
			ORDER BY title
		"""
		params: list[object] = [normalized_city]
		if limit is not None:
			query += " LIMIT %s"
			params.append(limit)

		with self._connect() as connection, connection.cursor() as cursor:
			cursor.execute(query, tuple(params))
			rows = cursor.fetchall()
		return [dict(row) for row in rows]


def get_service_repository() -> ServiceRepository:
	dsn = os.getenv("DATABASE_URL")
	if not dsn:
		raise RuntimeError("DATABASE_URL is not set")
	return ServiceRepository(dsn)


def initialize_database(repository: ServiceRepository) -> None:
	repository.initialize()
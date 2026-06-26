from __future__ import annotations

from dataclasses import asdict
import re

from db import ServiceRecord, ServiceRepository
from parser import BASE_URL, fetch_pricelist_html, normalize_city, parse_pricelist_html


def _parse_price_kzt(price_text: str | None) -> int | None:
	if not price_text:
		return None
	digits = re.sub(r"\D", "", price_text)
	return int(digits) if digits else None


def _parse_duration_days(duration_text: str | None) -> int | None:
	if not duration_text:
		return None
	match = re.search(r"\d+", duration_text)
	return int(match.group(0)) if match else None


class KDLSyncService:
	def __init__(self, repository: ServiceRepository) -> None:
		self._repository = repository

	def sync_city(self, city: str) -> int:
		normalized_city = normalize_city(city)
		run_id = self._repository.log_sync_start("kdlolymp", normalized_city)

		try:
			html = fetch_pricelist_html(normalized_city)
			items = parse_pricelist_html(html)
			records = [
				ServiceRecord(
					city=normalized_city,
					source_url=f"{BASE_URL}/pricelist/{normalized_city}",
					title=item.title,
					category=item.category,
					price_kzt=_parse_price_kzt(item.price),
					duration_days=_parse_duration_days(item.duration),
					currency="KZT",
					href=item.href,
					url=item.url,
					raw_payload=asdict(item),
				)
				for item in items
			]
			self._repository.upsert_services(records)
			self._repository.log_sync_finish(run_id, "success")
			return len(records)
		except Exception as exc:
			self._repository.log_sync_finish(run_id, "failed", str(exc))
			raise


def create_sync_service(repository: ServiceRepository) -> KDLSyncService:
	return KDLSyncService(repository)
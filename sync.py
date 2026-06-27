from __future__ import annotations

import logging
import re
from dataclasses import asdict

from db import ClinicRecord, ServiceRecord, ServiceRepository
from normalizer import CatalogCandidate, ServiceNormalizer
from parser import (
    extract_clinic_snapshot,
    fetch_pricelist_html,
    normalize_city,
    parse_pricelist_html,
)

logger = logging.getLogger(__name__)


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

    def _get_normalizer(self) -> ServiceNormalizer:
        catalog_rows = self._repository.get_catalog_candidates()
        candidates = [
            CatalogCandidate(
                catalog_id=str(row["catalog_id"]),
                name=str(row["name"]),
                category=str(row["category"]),
                synonyms=list(row["synonyms"] or []),
            )
            for row in catalog_rows
        ]
        return ServiceNormalizer(candidates)

    def sync_city(self, city: str) -> int:
        normalized_city = normalize_city(city)
        source_name = "kdlolymp"
        run_id = self._repository.log_sync_start(source_name, normalized_city)
        logger.info("Starting sync for %s/%s", source_name, normalized_city)

        try:
            payload = fetch_pricelist_html(normalized_city)
            self._repository.save_raw_fetch(
                source_name, normalized_city, payload.source_url, payload.html
            )
            clinic_snapshot = extract_clinic_snapshot(
                payload.html, normalized_city, payload.source_url
            )
            clinic_id = self._repository.ensure_clinic(
                ClinicRecord(
                    source_name=clinic_snapshot.source_name,
                    clinic_name=clinic_snapshot.clinic_name,
                    city=clinic_snapshot.city,
                    address=clinic_snapshot.address,
                    phone=clinic_snapshot.phone,
                    working_hours=clinic_snapshot.working_hours,
                    source_url=clinic_snapshot.source_url,
                    rating=clinic_snapshot.rating,
                    has_online_booking=clinic_snapshot.has_online_booking,
                    latitude=clinic_snapshot.latitude,
                    longitude=clinic_snapshot.longitude,
                )
            )

            items = parse_pricelist_html(payload.html)
            normalizer = self._get_normalizer()
            records: list[ServiceRecord] = []

            for item in items:
                match = normalizer.match(item.title, item.category)
                if match is None:
                    self._repository.touch_unmatched(
                        source_name, item.title, item.category
                    )

                records.append(
                    ServiceRecord(
                        city=normalized_city,
                        clinic_id=clinic_id,
                        source_name=source_name,
                        source_url=payload.source_url,
                        title=item.title,
                        category=match.category if match else item.category,
                        service_name_norm=match.normalized_name if match else None,
                        catalog_id=match.catalog_id if match else None,
                        price_kzt=_parse_price_kzt(item.price),
                        duration_days=_parse_duration_days(item.duration),
                        currency="KZT",
                        href=item.href,
                        url=item.url,
                        raw_payload=asdict(item),
                    )
                )

            self._repository.upsert_services(records)
            self._repository.purge_old_raw_fetches()
            self._repository.log_sync_finish(
                run_id, "success", processed_count=len(records)
            )
            logger.info(
                "Finished sync for %s/%s with %s records",
                source_name,
                normalized_city,
                len(records),
            )
            return len(records)
        except Exception as exc:
            logger.exception("Sync failed for %s/%s", source_name, normalized_city)
            self._repository.log_sync_finish(
                run_id, "failed", str(exc), processed_count=0
            )
            raise


def create_sync_service(repository: ServiceRepository) -> KDLSyncService:
    return KDLSyncService(repository)

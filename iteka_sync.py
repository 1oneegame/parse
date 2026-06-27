from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

try:
    from psycopg_pool import PoolClosed as _PoolClosed
except ImportError:  # на случай смены версии библиотеки
    _PoolClosed = Exception  # type: ignore[assignment,misc]

from db import ServiceRepository
from iteka_parser import (
    CATALOG_WORKERS,
    DrugListItem,
    DrugPageData,
    build_drug_page_url,
    fetch_drug_list_parallel,
    fetch_drug_page,
    has_next_page,
    parse_drug_list_html,
    parse_drug_page_html,
)

logger = logging.getLogger(__name__)

SOURCE_NAME = "iteka"
# Большой запас — пустые страницы отбрасываются, запросы дешевы.
MAX_CATALOG_PAGES = 1200
CATALOG_BATCH_SIZE = 50


class ItekaSync:
    def __init__(self, repository: ServiceRepository) -> None:
        self._repository = repository
        # Per-city locks: предотвращают одновременный deadlock от планировщика
        # + ручного запуска на одном городе.
        self._city_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _get_city_lock(self, city: str) -> threading.Lock:
        with self._locks_guard:
            if city not in self._city_locks:
                self._city_locks[city] = threading.Lock()
            return self._city_locks[city]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def sync_city(self, city: str, max_pharmacy_pages: int = 20) -> int:
        """Полный синк: каталог + детали аптек. Пропускается если синк уже идёт."""
        lock = self._get_city_lock(city)
        if not lock.acquire(blocking=False):
            logger.warning("Iteka sync for %s already running, skipping", city)
            return 0
        try:
            return self._do_sync_city(city, max_pharmacy_pages)
        except _PoolClosed:
            logger.warning(
                "Iteka sync aborted (city=%s): DB pool closed — app is shutting down",
                city,
            )
            return 0
        finally:
            lock.release()

    def _do_sync_city(self, city: str, max_pharmacy_pages: int) -> int:
        run_id = self._log_sync_start(SOURCE_NAME, city)
        if run_id is None:
            return 0  # БД недоступна ещё до начала синка
        logger.info("Iteka sync started: city=%s", city)
        try:
            all_items = self._sync_catalog(city)
            active_slugs = [item.slug for item in all_items]
            self._sync_details(city, all_items, max_pharmacy_pages)
            self._repository.deactivate_missing_iteka_drugs(city, active_slugs)
            self._log_sync_finish(run_id, "success", processed_count=len(all_items))
            logger.info("Iteka sync finished: city=%s total=%d", city, len(all_items))
            return len(all_items)
        except Exception as exc:
            logger.exception("Iteka sync failed: city=%s", city)
            self._log_sync_finish(run_id, "failed", str(exc), processed_count=0)
            raise

    def sync_catalog_only(self, city: str, max_pages: int = MAX_CATALOG_PAGES) -> int:
        """Каталог без деталей. Возвращает 409 если синк уже идёт."""
        lock = self._get_city_lock(city)
        if not lock.acquire(blocking=False):
            raise RuntimeError(f"Iteka sync for {city!r} is already running")
        try:
            run_id = self._log_sync_start(SOURCE_NAME + "_catalog", city)
            if run_id is None:
                return 0
            try:
                items = self._sync_catalog(city, max_pages=max_pages)
                self._log_sync_finish(run_id, "success", processed_count=len(items))
                return len(items)
            except _PoolClosed:
                logger.warning("Catalog sync aborted (city=%s): DB pool closed", city)
                return 0
            except Exception as exc:
                self._log_sync_finish(run_id, "failed", str(exc), processed_count=0)
                raise
        finally:
            lock.release()

    # ------------------------------------------------------------------
    # Safe DB helpers — не падают при закрытом пуле
    # ------------------------------------------------------------------

    def _log_sync_start(self, source_name: str, city: str) -> int | None:
        """Логирует старт синка. Возвращает None если пул закрыт."""
        try:
            return self._repository.log_sync_start(source_name, city)
        except _PoolClosed:
            logger.warning("Cannot log sync start: DB pool is closed")
            return None
        except Exception:
            logger.warning("Cannot log sync start", exc_info=True)
            return None

    def _log_sync_finish(
        self,
        run_id: int,
        status: str,
        error_message: str | None = None,
        processed_count: int = 0,
    ) -> None:
        """Логирует завершение синка. Молча игнорирует если пул закрыт."""
        try:
            self._repository.log_sync_finish(
                run_id, status, error_message, processed_count
            )
        except Exception:
            logger.warning(
                "Cannot persist sync finish to DB (pool may be closed)", exc_info=True
            )

    # ------------------------------------------------------------------
    # Phase 1: catalog
    # ------------------------------------------------------------------

    def _sync_catalog(
        self, city: str, max_pages: int = MAX_CATALOG_PAGES
    ) -> list[DrugListItem]:
        """
        Параллельный обход каталога через ThreadPoolExecutor.

        Вместо последовательного обхода с sleep запускает CATALOG_WORKERS потоков,
        каждый из которых занимает одну страницу каталога.
        Реальная задержка = сетевый RTT, не sleep.
        Пустые страницы (за пределами каталога) отбрасываются автоматически.
        """
        now = datetime.now(timezone.utc)
        page_items: dict[int, list[DrugListItem]] = {}

        def _fetch_page(page: int) -> tuple[int, list[DrugListItem]]:
            try:
                html = fetch_drug_list_parallel(city, page)
                return page, parse_drug_list_html(html, city)
            except Exception:
                logger.debug("Catalog page %d: fetch error", page, exc_info=True)
                return page, []

        logger.info(
            "Iteka catalog: parallel fetch, workers=%d, max_pages=%d",
            CATALOG_WORKERS,
            max_pages,
        )

        with ThreadPoolExecutor(max_workers=CATALOG_WORKERS) as executor:
            futures = {
                executor.submit(_fetch_page, p): p for p in range(1, max_pages + 1)
            }
            done_count = 0
            for future in as_completed(futures):
                page, items = future.result()
                if items:
                    page_items[page] = items
                done_count += 1
                if done_count % 100 == 0:
                    logger.info(
                        "Catalog progress: %d/%d checked, %d non-empty pages",
                        done_count,
                        MAX_CATALOG_PAGES,
                        len(page_items),
                    )

        # Собираем в порядке номера страницы
        all_items: list[DrugListItem] = []
        for p in sorted(page_items):
            all_items.extend(page_items[p])

        logger.info(
            "Iteka catalog done: %d pages, %d items", len(page_items), len(all_items)
        )

        # Сохраняем батчами
        batch: list[DrugListItem] = []
        for item in all_items:
            batch.append(item)
            if len(batch) >= CATALOG_BATCH_SIZE:
                self._flush_catalog_batch(batch, city, now)
                batch = []
        if batch:
            self._flush_catalog_batch(batch, city, now)

        return all_items

    def _flush_catalog_batch(
        self, items: list[DrugListItem], city: str, now: datetime
    ) -> None:
        self._repository.upsert_iteka_drugs(
            [
                {
                    "slug": item.slug,
                    "city": item.city,
                    "drug_id": item.drug_id,
                    "name": item.name,
                    "image_url": item.image_url,
                    "prescription_required": item.prescription_required,
                    "pharmacy_count": item.pharmacy_count,
                    "characteristics": {},  # заполняется в фазе 2
                    "source_url": build_drug_page_url(city, item.slug),
                    "parsed_at": now,
                    "detail_fetched_at": None,  # NULL = детали ещё не загружены
                }
                for item in items
            ]
        )

    # ------------------------------------------------------------------
    # Phase 2: details + pharmacy offers
    # ------------------------------------------------------------------

    def _sync_details(
        self, city: str, items: list[DrugListItem], max_pharmacy_pages: int
    ) -> None:
        total = len(items)
        for idx, item in enumerate(items, 1):
            try:
                self._process_drug(city, item, max_pharmacy_pages)
                logger.info("Iteka details %d/%d: slug=%s", idx, total, item.slug)
            except Exception:
                logger.warning(
                    "Iteka details: failed slug=%s, skipping",
                    item.slug,
                    exc_info=True,
                )

    def _process_drug(
        self, city: str, item: DrugListItem, max_pharmacy_pages: int
    ) -> None:
        drug_html = fetch_drug_page(city, item.slug, page=1)
        page_data: DrugPageData = parse_drug_page_html(drug_html, city, item.slug)
        all_offers = list(page_data.offers)

        for ph_page in range(2, max_pharmacy_pages + 1):
            if not has_next_page(drug_html):
                break
            drug_html = fetch_drug_page(city, item.slug, page=ph_page)
            extra = parse_drug_page_html(drug_html, city, item.slug)
            all_offers.extend(extra.offers)

        now = datetime.now(timezone.utc)

        # Обновляем запись лекарства с характеристиками из детальной страницы
        self._repository.upsert_iteka_drugs(
            [
                {
                    "slug": item.slug,
                    "city": city,
                    "drug_id": page_data.detail.drug_id or item.drug_id,
                    "name": item.name,
                    "image_url": item.image_url,
                    "prescription_required": item.prescription_required,
                    "pharmacy_count": item.pharmacy_count,
                    "characteristics": page_data.detail.characteristics,
                    "source_url": page_data.detail.source_url,
                    "parsed_at": now,
                    # Флаг: детальная страница уже загружалась — больше не перезапрашивать
                    "detail_fetched_at": now,
                }
            ]
        )

        if all_offers:
            self._repository.upsert_iteka_pharmacies(
                [
                    {
                        "pharmacy_id": offer.pharmacy_id,
                        "city": offer.city,
                        "name": offer.pharmacy_name,
                        "href": offer.pharmacy_href,
                        "url": offer.pharmacy_url,
                        "address": offer.address,
                        "latitude": offer.latitude,
                        "longitude": offer.longitude,
                        "phones": offer.phones,
                        "is_crown": offer.is_crown,
                        "has_delivery": offer.has_delivery,
                        "delivery_description": offer.delivery_description,
                    }
                    for offer in all_offers
                ]
            )
            self._repository.upsert_iteka_drug_offers(
                [
                    {
                        "drug_slug": offer.drug_slug,
                        "pharmacy_id": offer.pharmacy_id,
                        "city": offer.city,
                        "price_kzt": offer.price_kzt,
                        "is_open": offer.is_open,
                        "has_kaspi_red": offer.has_kaspi_red,
                        "updated_label": offer.updated_label,
                        "parsed_at": now,
                    }
                    for offer in all_offers
                ]
            )

        if page_data.price_history:
            self._repository.save_iteka_price_history(
                [
                    {
                        "drug_slug": item.slug,
                        "city": city,
                        "pharmacy_id": None,
                        "price_kzt": price,
                        "observed_at": now,
                    }
                    for _label, price in page_data.price_history
                ]
            )

    def fetch_drug_detail_and_save(
        self, city: str, drug: dict[str, Any], max_pharmacy_pages: int = 5
    ) -> None:
        """
        On-demand загрузка и кэширование деталей одного лекарства.
        Вызывается из API, когда пользователь открывает конкретное лекарство.
        Результат кэшируется в БД — следующий запрос работает без сетевых запросов.
        """
        from iteka_parser import DrugListItem

        item = DrugListItem(
            drug_id=drug.get("drug_id") or "",
            name=drug["name"],
            slug=drug["slug"],
            href=f"/{city}/medicaments/{drug['slug']}",
            url=f"https://i-teka.kz/{city}/medicaments/{drug['slug']}",
            image_url=drug.get("image_url"),
            prescription_required=bool(drug.get("prescription_required", False)),
            pharmacy_count=drug.get("pharmacy_count"),
            city=city,
        )
        self._process_drug(city, item, max_pharmacy_pages)
        logger.info(
            "On-demand detail fetched and cached: slug=%s city=%s", item.slug, city
        )


def create_iteka_sync(repository: ServiceRepository) -> ItekaSync:
    return ItekaSync(repository)

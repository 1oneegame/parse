from __future__ import annotations

import logging
import threading
from collections.abc import Sequence

from parser import normalize_city
from sync import KDLSyncService

logger = logging.getLogger(__name__)


class DailySyncScheduler:
    def __init__(
        self,
        service: KDLSyncService,
        cities: Sequence[str] | None = None,
        interval_seconds: int = 24 * 60 * 60,
    ) -> None:
        self._service = service
        self._cities = [normalize_city(city) for city in (cities or ["astana"])]
        self._interval_seconds = interval_seconds
        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="daily-sync-scheduler"
        )

    def start(self) -> None:
        if not self._thread.is_alive():
            logger.info("Starting scheduler for cities: %s", ", ".join(self._cities))
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            for city in self._cities:
                if self._stop_event.is_set():
                    return
                try:
                    self._service.sync_city(city)
                except Exception:
                    logger.exception("Scheduled sync failed for city=%s", city)
            self._stop_event.wait(self._interval_seconds)

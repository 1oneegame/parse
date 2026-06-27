from __future__ import annotations

import logging
import threading
from collections.abc import Sequence

from iteka_sync import ItekaSync
from parser import normalize_city
from sync import KDLSyncService

logger = logging.getLogger(__name__)


# Default: run twice a day. Override with SYNC_INTERVAL_SECONDS env var.
DEFAULT_INTERVAL_SECONDS = 12 * 60 * 60


class SyncScheduler:
    """
    Background thread scheduler that runs all source syncs on a fixed interval.

    How it works:
      1. On start(), launches a daemon thread.
      2. The thread immediately runs one full sync round for every configured city.
      3. After each round it sleeps for `interval_seconds` then repeats.
      4. stop() signals the thread to exit cleanly (no forced kill).

    The interval is wall-clock: if a sync takes 30 minutes and the interval is
    12 hours, the next sync starts 12 hours after the *previous one finished*.
    """

    def __init__(
        self,
        service: KDLSyncService,
        cities: Sequence[str] | None = None,
        interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
        iteka_service: ItekaSync | None = None,
    ) -> None:
        self._service = service
        self._iteka_service = iteka_service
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
                if self._iteka_service is not None:
                    try:
                        self._iteka_service.sync_city(city)
                    except Exception:
                        logger.exception(
                            "Iteka scheduled sync failed for city=%s", city
                        )
            self._stop_event.wait(self._interval_seconds)

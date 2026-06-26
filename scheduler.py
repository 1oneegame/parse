from __future__ import annotations

import threading

from sync import KDLSyncService


class DailySyncScheduler:
	def __init__(self, service: KDLSyncService, city: str = "astana", interval_seconds: int = 24 * 60 * 60) -> None:
		self._service = service
		self._city = city
		self._interval_seconds = interval_seconds
		self._stop_event = threading.Event()
		self._thread = threading.Thread(target=self._run, daemon=True)

	def start(self) -> None:
		if not self._thread.is_alive():
			self._thread.start()

	def stop(self) -> None:
		self._stop_event.set()
		if self._thread.is_alive():
			self._thread.join(timeout=2)

	def _run(self) -> None:
		while not self._stop_event.is_set():
			try:
				self._service.sync_city(self._city)
			except Exception:
				pass
			self._stop_event.wait(self._interval_seconds)
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from bs4.element import Tag

logger = logging.getLogger(__name__)

BASE_URL = "https://www.kdlolymp.kz"
PRICELIST_PATH = "/pricelist/{city}"
DEFAULT_TIMEOUT = 20
REQUEST_DELAY_SECONDS = float(os.getenv("REQUEST_DELAY_SECONDS", "1.0"))
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

_request_session = requests.Session()
_request_session.headers.update(
    {
        "User-Agent": USER_AGENT,
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    }
)
_request_lock = threading.Lock()
_last_request_at = 0.0


@dataclass(slots=True)
class ServiceItem:
    title: str
    category: str
    price: str | None
    duration: str | None
    href: str
    url: str


@dataclass(slots=True)
class ClinicSnapshot:
    source_name: str
    clinic_name: str
    city: str
    address: str | None
    phone: str | None
    working_hours: str | None
    source_url: str
    rating: float | None
    has_online_booking: bool
    latitude: float | None
    longitude: float | None


@dataclass(slots=True)
class PricelistPayload:
    html: str
    source_url: str


def normalize_city(city: str) -> str:
    cleaned = city.strip().lower()
    cleaned = re.sub(r"\s+", "-", cleaned)
    cleaned = cleaned.replace("_", "-")
    return cleaned


def build_pricelist_url(city: str) -> str:
    return urljoin(BASE_URL, PRICELIST_PATH.format(city=normalize_city(city)))


@lru_cache(maxsize=16)
def _load_robots_parser(base_url: str) -> RobotFileParser:
    parsed = urlparse(base_url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    parser = RobotFileParser()
    parser.set_url(robots_url)
    try:
        parser.read()
    except Exception as exc:
        logger.warning("Could not read robots.txt from %s: %s", robots_url, exc)
    return parser


def _ensure_fetch_allowed(url: str) -> None:
    parser = _load_robots_parser(BASE_URL)
    try:
        allowed = parser.can_fetch(USER_AGENT, url)
    except Exception as exc:
        logger.warning("Could not validate robots.txt for %s: %s", url, exc)
        return
    if not allowed:
        raise PermissionError(f"Fetching is disallowed by robots.txt: {url}")


def _respect_rate_limit() -> None:
    global _last_request_at
    with _request_lock:
        elapsed = time.monotonic() - _last_request_at
        wait_for = max(0.0, REQUEST_DELAY_SECONDS - elapsed)
        if wait_for > 0:
            time.sleep(wait_for)
        _last_request_at = time.monotonic()


def fetch_pricelist_html(city: str, timeout: int = DEFAULT_TIMEOUT) -> PricelistPayload:
    source_url = build_pricelist_url(city)
    _ensure_fetch_allowed(source_url)
    _respect_rate_limit()
    response = _request_session.get(source_url, timeout=timeout)
    response.raise_for_status()
    return PricelistPayload(html=response.text, source_url=source_url)


def _clean_text(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()


def _attr_to_text(value: Any) -> str:
    if isinstance(value, list):
        return _clean_text(" ".join(str(item) for item in value))
    if value is None:
        return ""
    return _clean_text(str(value))


def _node_text(node: Tag | None) -> str:
    if node is None:
        return ""
    return _clean_text(node.get_text(" ", strip=True))


def _extract_service_item(anchor: Tag, category_name: str) -> ServiceItem | None:
    title_node = anchor.select_one(".title")
    if title_node is None:
        return None

    category_node = anchor.select_one(".category")
    duration_node = anchor.select_one(".duration")
    price_node = anchor.select_one(".price")
    href = _attr_to_text(anchor.get("href"))
    title = _clean_text(title_node.get_text(" ", strip=True))
    if not title or not href:
        return None

    return ServiceItem(
        title=title,
        category=_node_text(category_node) or category_name,
        price=_node_text(price_node) or None,
        duration=_node_text(duration_node) or None,
        href=href,
        url=urljoin(BASE_URL, href),
    )


def parse_pricelist_html(html: str) -> list[ServiceItem]:
    soup = BeautifulSoup(html, "html.parser")
    items: list[ServiceItem] = []
    seen: set[tuple[str, str]] = set()

    for section in soup.select("div.analyzes"):
        header = section.select_one(".header h2")
        category_name = _clean_text(header.get_text(" ", strip=True)) if header else ""

        for anchor in section.select("a.analysis"):
            item = _extract_service_item(anchor, category_name)
            if item is None:
                continue
            item_key = (item.title, item.href)
            if item_key in seen:
                continue
            seen.add(item_key)
            items.append(item)

    return items


def _walk_json(value: object) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    if isinstance(value, dict):
        results.append(value)
        for nested in value.values():
            results.extend(_walk_json(nested))
    elif isinstance(value, list):
        for nested in value:
            results.extend(_walk_json(nested))
    return results


def _extract_ld_json(soup: BeautifulSoup) -> list[dict[str, object]]:
    payloads: list[dict[str, object]] = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text(strip=True)
        if not raw:
            continue
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError:
            continue
        payloads.extend(_walk_json(decoded))
    return payloads


def _extract_phone(soup: BeautifulSoup) -> str | None:
    tel_node = soup.select_one('a[href^="tel:"]')
    if tel_node is None:
        return None
    text = _clean_text(tel_node.get_text(" ", strip=True))
    if text:
        return text
    href = _attr_to_text(tel_node.get("href"))
    return href.replace("tel:", "", 1).strip() or None


def _extract_address_from_ld(payloads: list[dict[str, object]]) -> str | None:
    for payload in payloads:
        address = payload.get("address")
        if isinstance(address, dict):
            parts = [
                _clean_text(str(address.get("streetAddress") or "")),
                _clean_text(str(address.get("addressLocality") or "")),
                _clean_text(str(address.get("addressRegion") or "")),
            ]
            combined = ", ".join(part for part in parts if part)
            if combined:
                return combined
        if isinstance(address, str):
            cleaned = _clean_text(address)
            if cleaned:
                return cleaned
    return None


def _extract_hours_from_ld(payloads: list[dict[str, object]]) -> str | None:
    for payload in payloads:
        hours = payload.get("openingHours") or payload.get("openingHoursSpecification")
        if isinstance(hours, str):
            cleaned = _clean_text(hours)
            if cleaned:
                return cleaned
        if isinstance(hours, list):
            chunks: list[str] = []
            for entry in hours:
                if isinstance(entry, str):
                    cleaned = _clean_text(entry)
                    if cleaned:
                        chunks.append(cleaned)
                elif isinstance(entry, dict):
                    days = entry.get("dayOfWeek")
                    opens = _clean_text(str(entry.get("opens") or ""))
                    closes = _clean_text(str(entry.get("closes") or ""))
                    if isinstance(days, list):
                        days_text = ", ".join(str(day) for day in days)
                    else:
                        days_text = _clean_text(str(days or ""))
                    chunk = " ".join(
                        part for part in [days_text, opens, closes] if part
                    )
                    if chunk:
                        chunks.append(chunk)
            if chunks:
                return "; ".join(chunks)
    return None


def _to_float(value: object) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _extract_geo_from_ld(
    payloads: list[dict[str, object]],
) -> tuple[float | None, float | None]:
    for payload in payloads:
        geo = payload.get("geo")
        if not isinstance(geo, dict):
            continue
        lat = _to_float(geo.get("latitude"))
        lon = _to_float(geo.get("longitude"))
        if lat is not None and lon is not None:
            return lat, lon
    return None, None


def _extract_rating_from_ld(payloads: list[dict[str, object]]) -> float | None:
    for payload in payloads:
        aggregate_rating = payload.get("aggregateRating")
        if not isinstance(aggregate_rating, dict):
            continue
        rating_value = _to_float(aggregate_rating.get("ratingValue"))
        if rating_value is not None:
            return rating_value
    return None


def _extract_has_online_booking(soup: BeautifulSoup) -> bool:
    markers = ["online", "запис", "appointment", "book"]
    for node in soup.select("a, button, form"):
        text = _clean_text(node.get_text(" ", strip=True)).lower()
        if any(marker in text for marker in markers):
            return True
        href = _attr_to_text(node.get("href")).lower()
        if any(marker in href for marker in markers):
            return True
    return False


def extract_clinic_snapshot(html: str, city: str, source_url: str) -> ClinicSnapshot:
    soup = BeautifulSoup(html, "html.parser")
    payloads = _extract_ld_json(soup)
    title = _clean_text(soup.title.get_text(" ", strip=True)) if soup.title else ""
    city_slug = normalize_city(city)
    city_label = city_slug.replace("-", " ").title()
    clinic_name = "KDL Olymp"
    if title and title.lower() != f"анализы в {city_slug}".lower():
        clinic_name = title

    address = _extract_address_from_ld(payloads)
    phone = _extract_phone(soup)
    working_hours = _extract_hours_from_ld(payloads)
    latitude, longitude = _extract_geo_from_ld(payloads)
    rating = _extract_rating_from_ld(payloads)

    return ClinicSnapshot(
        source_name="kdlolymp",
        clinic_name=clinic_name if clinic_name else f"KDL Olymp {city_label}",
        city=city_slug,
        address=address,
        phone=phone,
        working_hours=working_hours,
        source_url=source_url,
        rating=rating,
        has_online_booking=_extract_has_online_booking(soup),
        latitude=latitude,
        longitude=longitude,
    )


def parse_pricelist(city: str) -> list[dict[str, str | None]]:
    payload = fetch_pricelist_html(city)
    return [asdict(item) for item in parse_pricelist_html(payload.html)]

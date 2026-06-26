from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from bs4.element import Tag


BASE_URL = "https://www.kdlolymp.kz"
PRICELIST_PATH = "/pricelist/{city}"
DEFAULT_TIMEOUT = 20


@dataclass(slots=True)
class ServiceItem:
	title: str
	category: str
	price: str | None
	duration: str | None
	href: str
	url: str


def normalize_city(city: str) -> str:
	cleaned = city.strip().lower()
	cleaned = re.sub(r"\s+", "-", cleaned)
	cleaned = cleaned.replace("_", "-")
	return cleaned


def build_pricelist_url(city: str) -> str:
	return urljoin(BASE_URL, PRICELIST_PATH.format(city=normalize_city(city)))


def fetch_pricelist_html(city: str, timeout: int = DEFAULT_TIMEOUT) -> str:
	response = requests.get(
		build_pricelist_url(city),
		timeout=timeout,
		headers={
			"User-Agent": (
				"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
				"AppleWebKit/537.36 (KHTML, like Gecko) "
				"Chrome/126.0.0.0 Safari/537.36"
			),
			"Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
		},
	)
	response.raise_for_status()
	return response.text


def _clean_text(value: str | None) -> str:
	if not value:
		return ""
	return re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()


def _extract_service_item(anchor: Tag, category_name: str) -> ServiceItem | None:
	title_node = anchor.select_one(".title")
	if title_node is None:
		return None

	category_node = anchor.select_one(".category")
	duration_node = anchor.select_one(".duration")
	price_node = anchor.select_one(".price")
	href = _clean_text(anchor.get("href"))

	return ServiceItem(
		title=_clean_text(title_node.get_text(" ", strip=True)),
		category=_clean_text(category_node.get_text(" ", strip=True)) or category_name,
		price=_clean_text(price_node.get_text(" ", strip=True)) or None,
		duration=_clean_text(duration_node.get_text(" ", strip=True)) or None,
		href=href,
		url=urljoin(BASE_URL, href) if href else BASE_URL,
	)


def parse_pricelist_html(html: str) -> list[ServiceItem]:
	soup = BeautifulSoup(html, "html.parser")
	items: list[ServiceItem] = []

	for section in soup.select("div.analyzes"):
		header = section.select_one(".header h2")
		category_name = _clean_text(header.get_text(" ", strip=True)) if header else ""

		for anchor in section.select("a.analysis"):
			item = _extract_service_item(anchor, category_name)
			if item is not None:
				items.append(item)

	return items


def parse_pricelist(city: str) -> list[dict[str, str | None]]:
	html = fetch_pricelist_html(city)
	return [asdict(item) for item in parse_pricelist_html(html)]

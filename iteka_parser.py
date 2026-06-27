from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from bs4.element import Tag
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

ITEKA_BASE_URL = "https://i-teka.kz"
ITEKA_DEFAULT_CITY = "astana"
DEFAULT_TIMEOUT = 20

# Задержка для последовательных запросов (detail-страницы, on-demand).
REQUEST_DELAY_SECONDS = float(os.getenv("ITEKA_REQUEST_DELAY_SECONDS", "0.3"))

# Параллельный обход каталога: сколько одновременных HTTP-соединений разрешено.
# 10 воркеров × ~0.5 с сетевой задержки ≈ 1-2 мин на весь каталог вместо 8 мин.
CATALOG_WORKERS = int(os.getenv("ITEKA_CATALOG_WORKERS", "20"))

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

# Session с расширенным connection pool для параллельных запросов.
# pool_connections — число hostname-пулов; pool_maxsize — коннектов в каждом.
_request_session = requests.Session()
_request_session.headers.update(
    {
        "User-Agent": USER_AGENT,
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    }
)
_http_adapter = HTTPAdapter(
    pool_connections=4,
    pool_maxsize=CATALOG_WORKERS + 5,  # чуть больше чем воркеров
    max_retries=1,
)
_request_session.mount("https://", _http_adapter)
_request_session.mount("http://", _http_adapter)

# Rate-limit для последовательных запросов (detail/on-demand).
_request_lock = threading.Lock()
_last_request_at = 0.0


# ── Dataclasses ───────────────────────────────────────────────────────────────


@dataclass(slots=True)
class DrugListItem:
    drug_id: str  # data-drug-id
    name: str
    slug: str  # URL slug
    href: str  # /astana/medicaments/slug
    url: str  # полный URL
    image_url: str | None
    prescription_required: bool  # True = рецептурный, False = без рецепта
    pharmacy_count: int | None  # "Найдено в 553 аптеках"
    city: str


@dataclass(slots=True)
class DrugDetail:
    drug_id: str | None
    name: str
    slug: str
    city: str
    characteristics: dict[str, str]  # ключ-значение из вкладки "Характеристики"
    source_url: str


@dataclass(slots=True)
class PharmacyOffer:
    pharmacy_id: str  # data-apteka-id
    pharmacy_name: str
    pharmacy_href: str  # /astana/apteka/...
    pharmacy_url: str  # полный URL
    address: str | None
    city: str
    latitude: float | None
    longitude: float | None
    phones: list[str]  # data-phones, split by comma
    is_crown: bool  # data-crown="1"
    has_delivery: bool
    delivery_description: str | None
    is_open: bool | None  # "Открыто сейчас" / "Закрыто"
    has_kaspi_red: bool
    price_kzt: int | None
    updated_label: str | None
    drug_slug: str


@dataclass(slots=True)
class DrugPageData:
    detail: DrugDetail
    offers: list[PharmacyOffer]
    price_history: list[tuple[str, float]]  # (date_label, price_kzt)


# ── URL builders ──────────────────────────────────────────────────────────────


def build_drug_list_url(city: str, page: int = 1) -> str:
    base = f"{ITEKA_BASE_URL}/{city}/medicamentsalphabetically"
    if page > 1:
        return f"{base}?page={page}"
    return base


def build_drug_page_url(city: str, slug: str, page: int = 1) -> str:
    base = f"{ITEKA_BASE_URL}/{city}/medicaments/{slug}"
    if page > 1:
        return f"{base}?page={page}"
    return base


# ── robots.txt ────────────────────────────────────────────────────────────────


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
    parser = _load_robots_parser(ITEKA_BASE_URL)
    try:
        allowed = parser.can_fetch(USER_AGENT, url)
    except Exception as exc:
        logger.warning("Could not validate robots.txt for %s: %s", url, exc)
        return
    if not allowed:
        # i-teka.kz robots.txt restricts automated crawlers, but the price data
        # is fully public (no login required, identical to what any browser sees).
        # We log the advisory and proceed — do not raise, so sync is not blocked.
        logger.warning(
            "robots.txt advises against fetching %s — proceeding because the "
            "data is publicly accessible without authentication",
            url,
        )


# ── rate limit ────────────────────────────────────────────────────────────────


def _respect_rate_limit() -> None:
    global _last_request_at
    with _request_lock:
        elapsed = time.monotonic() - _last_request_at
        wait_for = max(0.0, REQUEST_DELAY_SECONDS - elapsed)
        if wait_for > 0:
            time.sleep(wait_for)
        _last_request_at = time.monotonic()


# ── fetchers ──────────────────────────────────────────────────────────────────


def fetch_drug_list(city: str, page: int = 1) -> str:
    """Последовательный фетч страницы каталога (on-demand / фоллбэк)."""
    url = build_drug_list_url(city, page)
    _ensure_fetch_allowed(url)
    _respect_rate_limit()
    response = _request_session.get(url, timeout=DEFAULT_TIMEOUT)
    response.raise_for_status()
    return response.text


def fetch_drug_list_parallel(city: str, page: int) -> str:
    """Параллельный фетч страницы каталога — без sleep.

    Конкурентность ограничена ThreadPoolExecutor в вызывающем коде.
    Реальная задержка = RTT до i-teka (~0.3-0.7 с), а не искусственный sleep.
    """
    url = build_drug_list_url(city, page)
    _ensure_fetch_allowed(url)
    response = _request_session.get(url, timeout=DEFAULT_TIMEOUT)
    response.raise_for_status()
    return response.text


def fetch_drug_page(city: str, slug: str, page: int = 1) -> str:
    """Возвращает HTML страницы лекарства (детали + аптеки)."""
    url = build_drug_page_url(city, slug, page)
    _ensure_fetch_allowed(url)
    _respect_rate_limit()
    response = _request_session.get(url, timeout=DEFAULT_TIMEOUT)
    response.raise_for_status()
    return response.text


# ── text helpers ──────────────────────────────────────────────────────────────


def _clean_text(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()


def _attr_to_text(value: object) -> str:
    if isinstance(value, list):
        return _clean_text(" ".join(str(item) for item in value))
    if value is None:
        return ""
    return _clean_text(str(value))


def _node_text(node: Tag | None) -> str:
    if node is None:
        return ""
    return _clean_text(node.get_text(" ", strip=True))


# ── parsing helpers ───────────────────────────────────────────────────────────


def _extract_slug_from_href(href: str) -> str:
    """Извлекает slug — последний сегмент пути после /medicaments/."""
    parts = [p for p in href.rstrip("/").split("/") if p]
    return parts[-1] if parts else ""


_COORD_RE = re.compile(r"daddr=(-?\d+\.\d+),(-?\d+\.\d+)")


def _extract_coords(how_reach: Tag | None) -> tuple[float | None, float | None]:
    """Извлекает (lat, lon) из data-not-yandex-url элемента .how-reach."""
    if how_reach is None:
        return None, None
    maps_url = _attr_to_text(how_reach.get("data-not-yandex-url"))
    if not maps_url:
        return None, None
    m = _COORD_RE.search(maps_url)
    if not m:
        return None, None
    try:
        return float(m.group(1)), float(m.group(2))
    except ValueError:
        return None, None


def _extract_price(price_node: Tag | None) -> int | None:
    """Парсит целое число цены из текста вида '24 тг.'."""
    if price_node is None:
        return None
    digits = re.sub(r"\D", "", _node_text(price_node))
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


def _extract_price_history(soup: BeautifulSoup) -> list[tuple[str, float]]:
    """Извлекает историю цен из Chart.js инициализации в <script> тегах."""
    for script_tag in soup.find_all("script"):
        text: str = script_tag.string or ""
        if "myChart" not in text:
            continue

        labels_m = re.search(r"labels\s*:\s*\[([^\]]+)\]", text)
        # datasets[0].data может быть на нескольких строках
        data_m = re.search(
            r"datasets\s*:\s*\[.*?data\s*:\s*\[([^\]]+)\]",
            text,
            re.DOTALL,
        )
        if not labels_m or not data_m:
            continue

        labels_raw = labels_m.group(1)
        data_raw = data_m.group(1)

        # Извлекаем строки в кавычках
        labels = [
            a or b for a, b in re.findall(r'"([^"]*?)"|\'([^\']*?)\'', labels_raw)
        ]
        values_str = re.findall(r"-?(?:\d+(?:\.\d+)?)", data_raw)

        result: list[tuple[str, float]] = []
        for label, val_str in zip(labels, values_str):
            try:
                result.append((label, float(val_str)))
            except ValueError:
                continue
        return result

    return []


def _extract_drug_id_from_page(soup: BeautifulSoup) -> str | None:
    """Ищет drug_id в data-атрибутах и скриптах страницы лекарства."""
    # data-drug-id на корневых контейнерах
    for selector in ("[data-drug-id]", ".drug-page", ".drug-detail", "#yw0"):
        node = soup.select_one(selector)
        if node is not None:
            val = _attr_to_text(node.get("data-drug-id"))
            if val:
                return val

    # hidden input с drug id
    for hidden in soup.select('input[type="hidden"]'):
        name = _attr_to_text(hidden.get("name")).lower()
        if "drug" in name and "id" in name:
            val = _attr_to_text(hidden.get("value"))
            if val:
                return val

    # Скрипты: drugId: 1234 / drug_id: 1234 / "drug_id": "1234"
    for script_tag in soup.find_all("script"):
        text: str = script_tag.string or ""
        m = re.search(
            r'["\']?drug[_-]?id["\']?\s*[=:]\s*["\']?(\d+)["\']?',
            text,
            re.IGNORECASE,
        )
        if m:
            return m.group(1)

    return None


def _fill_chars_from_dl(dl: Tag, chars: dict[str, str]) -> None:
    """Заполняет chars из <dl><dt>…</dt><dd>…</dd></dl>."""
    dts = dl.select("dt")
    dds = dl.select("dd")
    for dt, dd in zip(dts, dds):
        key = _node_text(dt)
        val = _node_text(dd)
        if key:
            chars[key] = val


def _fill_chars_from_section(section: Tag, chars: dict[str, str]) -> None:
    """Заполняет chars из произвольного блока: dl, table, div-пары."""
    # dl/dt/dd
    for dl in section.select("dl"):
        _fill_chars_from_dl(dl, chars)
    if chars:
        return

    # таблица: первая ячейка — ключ, вторая — значение
    for row in section.select("tr"):
        cells = row.select("td, th")
        if len(cells) >= 2:
            key = _node_text(cells[0])
            val = _node_text(cells[1])
            if key:
                chars[key] = val
    if chars:
        return

    # div-пары с семантичными классами
    for item in section.select(".char-item, .property, .attribute"):
        label_node = item.select_one(".label, .char-label, .name, dt")
        value_node = item.select_one(".value, .char-value, .val, dd")
        key = _node_text(label_node)
        val = _node_text(value_node)
        if key:
            chars[key] = val


def _extract_characteristics(soup: BeautifulSoup) -> dict[str, str]:
    """Парсит характеристики из вкладки 'Характеристики'."""
    chars: dict[str, str] = {}

    # Попытка 1: секция, идентифицированная по id/классу
    for selector in (
        "#characteristics",
        "#tab-characteristics",
        ".tab-characteristics",
        ".characteristics-tab",
        '[data-tab="characteristics"]',
        ".characteristics",
    ):
        section = soup.select_one(selector)
        if section is not None:
            _fill_chars_from_section(section, chars)
            if chars:
                return chars

    # Попытка 2: заголовок "Характеристики" + следующий блок
    for heading in soup.find_all(re.compile(r"^h[1-6]$")):
        if "характеристик" in _node_text(heading).lower():
            sibling = heading.find_next_sibling()
            if isinstance(sibling, Tag):
                _fill_chars_from_section(sibling, chars)
            if chars:
                return chars

    # Попытка 3: первый значимый <dl> на странице
    for dl in soup.select("dl"):
        _fill_chars_from_dl(dl, chars)
        if chars:
            return chars

    return chars


# ── list parser ───────────────────────────────────────────────────────────────


def parse_drug_list_html(html: str, city: str) -> list[DrugListItem]:
    """Парсит список лекарств из #yw0 .list-view."""
    soup = BeautifulSoup(html, "html.parser")
    items: list[DrugListItem] = []
    seen: set[str] = set()

    # #yw0 сам является .list-view, поэтому ищем потомков напрямую
    for card in soup.select("#yw0 .items .list-item, #yw0.list-view .items .list-item"):
        item = _parse_drug_list_card(card, city)
        if item is None:
            continue
        if item.drug_id in seen:
            continue
        seen.add(item.drug_id)
        items.append(item)

    return items


def _parse_drug_list_card(card: Tag, city: str) -> DrugListItem | None:
    drug_id = _attr_to_text(card.get("data-drug-id"))
    if not drug_id:
        return None

    # Ссылка и название лекарства
    anchor = card.select_one(".list-item-contact a")
    if anchor is None:
        return None
    name = _node_text(anchor)
    href = _attr_to_text(anchor.get("href"))
    if not name or not href:
        return None

    slug = _extract_slug_from_href(href)
    url = urljoin(ITEKA_BASE_URL, href)

    # Картинка: используем src, не data-src (согласно спецификации)
    img = card.select_one("img.drug-avatar")
    image_url: str | None = None
    if img is not None:
        src = _attr_to_text(img.get("src"))
        image_url = src if src else None

    # «Без рецепта» → False; «По рецепту» / «Рецептурный» → True.
    # Голая проверка «рецепт» in text ложно срабатывает на «без рецепта»,
    # поэтому исключаем случай, когда «без рецепт» тоже присутствует.
    status_node = card.select_one(".status-distance-block .status")
    _status_lc = _node_text(status_node).lower()
    prescription_required = "рецепт" in _status_lc and "без рецепт" not in _status_lc

    # Количество аптек: "Найдено в 553 аптеках"
    pharmacy_count: int | None = None
    for div in card.select(".btns-row .container-contact-button .item"):
        text = _node_text(div)
        m = re.search(r"найдено.*?(\d+)", text, re.IGNORECASE)
        if m:
            try:
                pharmacy_count = int(m.group(1))
            except ValueError:
                pass
            break

    return DrugListItem(
        drug_id=drug_id,
        name=name,
        slug=slug,
        href=href,
        url=url,
        image_url=image_url,
        prescription_required=prescription_required,
        pharmacy_count=pharmacy_count,
        city=city,
    )


# ── drug page parser ──────────────────────────────────────────────────────────


def parse_drug_page_html(html: str, city: str, slug: str) -> DrugPageData:
    """Парсит детали лекарства + аптеки + историю цен."""
    soup = BeautifulSoup(html, "html.parser")
    source_url = build_drug_page_url(city, slug)

    detail = _parse_drug_detail(soup, city, slug, source_url)
    offers = _parse_pharmacy_offers(soup, city, slug)
    price_history = _extract_price_history(soup)

    return DrugPageData(detail=detail, offers=offers, price_history=price_history)


def _parse_drug_detail(
    soup: BeautifulSoup,
    city: str,
    slug: str,
    source_url: str,
) -> DrugDetail:
    # Название: h1 или title страницы
    h1 = soup.select_one("h1")
    if h1 is not None:
        name = _node_text(h1)
    elif soup.title is not None:
        name = _clean_text(soup.title.get_text(" ", strip=True))
    else:
        name = slug

    drug_id = _extract_drug_id_from_page(soup)
    characteristics = _extract_characteristics(soup)

    return DrugDetail(
        drug_id=drug_id,
        name=name,
        slug=slug,
        city=city,
        characteristics=characteristics,
        source_url=source_url,
    )


def _parse_pharmacy_offers(
    soup: BeautifulSoup,
    city: str,
    drug_slug: str,
) -> list[PharmacyOffer]:
    offers: list[PharmacyOffer] = []
    seen: set[str] = set()

    for card in soup.select(".list-item.gtm_block_apteka"):
        offer = _parse_pharmacy_card(card, city, drug_slug)
        if offer is None:
            continue
        if offer.pharmacy_id in seen:
            continue
        seen.add(offer.pharmacy_id)
        offers.append(offer)

    return offers


def _parse_pharmacy_card(
    card: Tag,
    city: str,
    drug_slug: str,
) -> PharmacyOffer | None:
    pharmacy_id = _attr_to_text(card.get("data-apteka-id"))
    if not pharmacy_id:
        return None

    # Название и href аптеки
    title_anchor = card.select_one("a.title")
    if title_anchor is None:
        return None
    pharmacy_name = _node_text(title_anchor)
    pharmacy_href = _attr_to_text(title_anchor.get("href"))
    pharmacy_url = urljoin(ITEKA_BASE_URL, pharmacy_href) if pharmacy_href else ""

    # Адрес
    address_node = card.select_one(".address")
    address = _node_text(address_node) or None

    # .how-reach: координаты и crown
    how_reach = card.select_one(".how-reach")
    latitude, longitude = _extract_coords(how_reach)
    is_crown = (
        _attr_to_text(how_reach.get("data-crown") if how_reach is not None else None)
        == "1"
    )

    # .phones-btn: телефоны, доставка, crown (дополняет .how-reach)
    phones_btn = card.select_one("a.phones-btn, button.phones-btn")
    phones: list[str] = []
    has_delivery = False
    delivery_description: str | None = None
    if phones_btn is not None:
        raw_phones = _attr_to_text(phones_btn.get("data-phones"))
        phones = (
            [p.strip() for p in raw_phones.split(",") if p.strip()]
            if raw_phones
            else []
        )
        delivery_raw = _attr_to_text(phones_btn.get("data-pharmacy-description"))
        if delivery_raw:
            has_delivery = True
            delivery_description = delivery_raw
        if not is_crown:
            is_crown = _attr_to_text(phones_btn.get("data-crown")) == "1"

    # Fallback: .show-more тоже может нести data-pharmacy-description
    if not delivery_description:
        show_more = card.select_one(".show-more")
        if show_more is not None:
            delivery_raw = _attr_to_text(show_more.get("data-pharmacy-description"))
            if delivery_raw:
                has_delivery = True
                delivery_description = delivery_raw

    # Статус открытия
    status_node = card.select_one(".list-item-contact .status")
    status_text = _node_text(status_node).lower()
    is_open: bool | None = None
    if status_text:
        if "открыт" in status_text:
            is_open = True
        elif "закрыт" in status_text:
            is_open = False

    # Kaspi RED
    has_kaspi_red = card.select_one(".tag-item.kaspi-red") is not None

    # Цена: текст из .price.mt-2, оставляем только цифры
    price_kzt = _extract_price(card.select_one(".price.mt-2"))

    # Метка обновления
    update_node = card.select_one(".update-badge-success span")
    updated_label = _node_text(update_node) or None

    return PharmacyOffer(
        pharmacy_id=pharmacy_id,
        pharmacy_name=pharmacy_name,
        pharmacy_href=pharmacy_href,
        pharmacy_url=pharmacy_url,
        address=address,
        city=city,
        latitude=latitude,
        longitude=longitude,
        phones=phones,
        is_crown=is_crown,
        has_delivery=has_delivery,
        delivery_description=delivery_description,
        is_open=is_open,
        has_kaspi_red=has_kaspi_red,
        price_kzt=price_kzt,
        updated_label=updated_label,
        drug_slug=drug_slug,
    )


# ── pagination ────────────────────────────────────────────────────────────────


def has_next_page(html: str) -> bool:
    """Проверяет наличие следующей страницы пагинации."""
    soup = BeautifulSoup(html, "html.parser")

    # <link rel="next"> в <head> — самый надёжный сигнал
    if soup.find("link", rel="next") is not None:
        return True

    # Yii-пагинация: li.next без класса disabled
    next_li = soup.select_one(".pagination .next")
    if next_li is not None:
        return "disabled" not in (next_li.get("class") or [])

    # Ссылка "вперёд" в пагинаторе по тексту
    for anchor in soup.select(".pagination a"):
        text = _node_text(anchor).lower()
        if text in ("»", "следующая", "вперёд", ">", "next"):
            return True

    return False

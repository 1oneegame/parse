# MedServicePrice Backend

Бэкенд MVP для агрегации цен на медицинские услуги и лекарства в Казахстане.

---

## Что это

Платформа автоматически собирает прайс-листы с публичных сайтов медицинских организаций,
нормализует названия услуг, хранит историю цен и предоставляет REST API для поиска
и сравнения предложений.

Аналог Aviasales — но для медицины. Пользователь ищет «Общий анализ крови» и видит
цены во всех лабораториях города, не обходя каждый сайт вручную.

---

## Источники данных

| Источник | Тип | Что собираем |
|---|---|---|
| `kdlolymp.kz` | Лаборатория KDL Olymp | Анализы, цены, сроки |
| `i-teka.kz` | Справочник лекарств | Лекарства, аптеки, цены |

---

## Зачем нужен sync и как он работает

### Проблема

Запрашивать внешние сайты напрямую при каждом запросе пользователя нельзя:
- сторонние сайты отвечают медленно (1–5 с) — UI становится неудобным
- они могут быть недоступны — тогда наш сервис тоже «падает»
- частые запросы нарушают правила использования и `robots.txt`
- нельзя сравнивать данные из разных источников «на лету»

### Решение: pull-и-кэш

```
Внешние сайты          Наш бэкенд              Пользователь
─────────────          ──────────              ────────────
kdlolymp.kz  ──┐                              GET /search
i-teka.kz    ──┤  SyncScheduler (фон)  ──►  PostgreSQL ──► FastAPI
               │  каждые 12 часов
               └► парсит HTML ──► нормализует ──► сохраняет в БД
```

Фоновый планировщик **периодически** обходит источники и обновляет базу данных.
Пользователи всегда работают с локальной базой — быстро и независимо от доступности
внешних сайтов. Данные старше 30 дней не показываются как актуальные.

### Что делает sync за один запуск

**KDL Olymp (`sync.py → KDLSyncService`)**:
1. Загружает HTML прайс-листа города (`/pricelist/{city}`)
2. Сохраняет сырой HTML в `raw_fetches` (аудит, 90 дней)
3. Парсит список услуг: название, категория, цена, срок
4. Сопоставляет услугу со справочником (`service_catalog`) — нормализация
5. Услуги без совпадения попадают в `unmatched_queue` для ручной разметки
6. Upsert записей в `service_records`; если цена изменилась — точка в `price_history`
7. Услуги, исчезнувшие с сайта, помечаются `is_active = FALSE`

**i-teka (`iteka_sync.py → ItekaSync`)**:
1. Постранично обходит каталог лекарств (`/astana/medicaments?page=N`)
2. Для каждого лекарства загружает его страницу — детали + список аптек
3. Список аптек тоже может быть пагинирован (до 20 страниц)
4. Извлекает историю цен из инициализации Chart.js в `<script>` тегах
5. Upsert: `iteka_drugs` → `iteka_pharmacies` → `iteka_drug_offers`
6. Лекарства, пропавшие из каталога, помечаются `is_active = FALSE`

### Планировщик — почему threading, не cron

Используется встроенный `threading.Event.wait()` без внешних зависимостей:

```python
# scheduler.py — упрощённая схема
while not stop_event.is_set():
    for city in cities:
        kdl_service.sync_city(city)    # KDL Olymp
        iteka_service.sync_city(city)  # i-teka
    stop_event.wait(interval_seconds)  # ждём следующего запуска
```

**Преимущества перед cron / Celery:**
- нет внешней инфраструктуры (Redis, beat-воркер, crontab на сервере)
- поток стартует вместе с FastAPI и останавливается вместе с ним
- грейсфул-стоп: `stop_event.set()` — поток доделывает текущий синк и выходит
- первый синк запускается сразу при старте приложения

**Ограничение:** перезапуск приложения сбрасывает таймер. Для продакшена с гарантированным
расписанием можно добавить внешний cron только как `POST /sync/{city}` trigger — логика
парсинга и хранения останется той же.

По умолчанию — **каждые 12 часов** (2 раза в день). Настраивается через `SYNC_INTERVAL_SECONDS`.

---

## Как работает программа end-to-end

```
uvicorn main:app
       │
       ▼
lifespan()
  ├── initialize_database()   ← создаёт таблицы, сидирует справочник, бэкфилл
  ├── SyncScheduler.start()   ← запускает фоновый поток
  │     └─ первый sync запускается немедленно
  └── FastAPI готов принимать запросы
```

### Жизненный цикл запроса пользователя

```
GET /search?q=оак&city=astana
      │
      ▼
FastAPI handler
      │
      ▼
ServiceRepository.search_services()
      │  SELECT из service_records + clinics + service_catalog
      │  полнотекстовый поиск через tsvector
      ▼
JSON ответ (< 100 мс)
```

### Жизненный цикл фонового синка

```
SyncScheduler._run()
      │
      ├─ KDLSyncService.sync_city("astana")
      │     ├─ fetch HTML (robots.txt check + rate limit)
      │     ├─ save raw HTML → raw_fetches
      │     ├─ parse HTML → list[ServiceItem]
      │     ├─ normalize → match с service_catalog
      │     ├─ upsert → service_records
      │     ├─ if price changed → price_history
      │     └─ deactivate missing services
      │
      ├─ ItekaSync.sync_city("astana")
      │     ├─ paginate /medicaments?page=N → list[DrugListItem]
      │     ├─ for each drug: fetch detail page + pharmacy pages
      │     ├─ parse → DrugPageData (detail + offers + price_history)
      │     ├─ upsert → iteka_drugs
      │     ├─ upsert → iteka_pharmacies
      │     ├─ upsert → iteka_drug_offers
      │     ├─ save → iteka_drug_price_history
      │     └─ deactivate missing drugs
      │
      └─ sleep(interval_seconds) → повтор
```

---

## Схема базы данных

### KDL Olymp

| Таблица | Что хранит |
|---|---|
| `clinics` | Клиника/источник: название, город, контакты, координаты |
| `service_records` | Активные услуги с ценой, сроком, ссылкой |
| `service_catalog` | Нормализованный справочник услуг (id, синонимы, категория) |
| `unmatched_queue` | Услуги без соответствия в справочнике — очередь ручной разметки |
| `price_history` | Снапшоты цен по времени |
| `raw_fetches` | Сырой HTML (аудит, 90 дней) |
| `sync_runs` | Журнал запусков синка |

### i-teka (лекарства)

| Таблица | Что хранит |
|---|---|
| `iteka_drugs` | Лекарство: slug, название, изображение, характеристики |
| `iteka_pharmacies` | Аптека: название, адрес, координаты, телефоны |
| `iteka_drug_offers` | Наличие лекарства в аптеке + текущая цена |
| `iteka_drug_price_history` | История цен из Chart.js графика на сайте |

---

## Структура проекта

```
parse/
├── main.py           — FastAPI app, маршруты, lifespan
├── parser.py         — парсер kdlolymp.kz (fetch, robots, rate-limit, HTML)
├── iteka_parser.py   — парсер i-teka.kz (fetch, robots, rate-limit, HTML)
├── sync.py           — sync-сервис KDL: оркестрация, нормализация, upsert
├── iteka_sync.py     — sync-сервис i-teka: оркестрация, пагинация, upsert
├── scheduler.py      — фоновый планировщик (threading)
├── db.py             — схема БД, ServiceRepository, все SQL-запросы
├── normalizer.py     — нечёткое сопоставление с service_catalog
├── catalog_seed.py   — начальный справочник нормализованных услуг
└── requirements.txt
```

---

## Требования

- Python 3.12+
- PostgreSQL 14+

---

## Установка

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

---

## Переменные окружения

### Обязательные

```env
DATABASE_URL=postgresql://user:password@host:5432/dbname
```

### Опциональные

```env
# Уровень логирования
LOG_LEVEL=INFO

# Города для автосинка через запятую
SYNC_CITIES=astana,almaty,shymkent

# Интервал между синками в секундах (по умолчанию 12 часов = 2 раза в день)
SYNC_INTERVAL_SECONDS=43200

# Пауза между HTTP-запросами к внешним сайтам (уважение к rate limit)
REQUEST_DELAY_SECONDS=1.0
```

---

## Запуск

```powershell
uvicorn main:app --reload
```

При старте приложение:
1. Создаёт / обновляет схему БД
2. Сидирует справочник услуг (`service_catalog`)
3. Бэкфиллит ссылки на клиники в старых записях
4. Запускает фоновый планировщик — **первый синк стартует немедленно**

---

## API

### Системные

```http
GET /
```
Возвращает статус сервиса и список активных фич.

```http
GET /sync/status?limit=20
```
Журнал последних запусков синка (время, статус, количество записей).

---

### KDL — ручной синк

```http
POST /sync/astana
```
Немедленный синк для города. Блокирующий вызов.

---

### Поиск медицинских услуг

```http
GET /search
```

| Параметр | Тип | Описание |
|---|---|---|
| `q` | string | Полнотекстовый поиск по названию |
| `city` | string | Город (нормализуется) |
| `category` | string | Категория услуги |
| `min_price` | int | Минимальная цена (₸) |
| `max_price` | int | Максимальная цена (₸) |
| `rating_min` | float | Минимальный рейтинг клиники |
| `has_online_booking` | bool | Только с онлайн-записью |
| `sort_by` | string | `price_asc` \| `price_desc` \| `updated_at` \| `updated_at_asc` |
| `limit` | int | До 200, по умолчанию 50 |
| `offset` | int | Пагинация |

```http
GET /pricelist/astana
```
Все активные услуги города (до 1000).

---

### Клиники

```http
GET /clinics?city=astana&limit=100&offset=0
GET /clinics/{clinic_id}
```

Карточка клиники (`GET /clinics/{clinic_id}`) возвращает контакты + все активные услуги.

```http
GET /map/clinics?city=astana
```
Маркеры для карты: координаты, название, адрес.

```http
GET /compare?clinic_ids=<uuid1>&clinic_ids=<uuid2>&q=оак
```
Сравнение до 4 клиник по услуге.

---

### История цен услуг KDL

```http
GET /services/{service_id}/history
```

---

### Справочник и нормализация

```http
GET /catalog?q=кров&limit=50
```
Поиск по нормализованному справочнику (для автодополнения).

```http
POST /catalog
Content-Type: application/json

{
  "name": "Общий анализ крови (ОАК)",
  "category": "laboratory",
  "synonyms": ["оак", "общий анализ крови", "CBC"]
}
```

```http
GET /unmatched?limit=100&unresolved_only=true
```
Услуги без совпадения в справочнике — очередь для ручной разметки.

```http
POST /unmatched/{id}/resolve
Content-Type: application/json

{ "catalog_id": "<uuid>" }
```
Привязать услугу к записи справочника.

---

### Справочники городов и категорий

```http
GET /cities
GET /categories
```

---

### i-teka — лекарства

#### Каталог лекарств

```http
GET /drugs?city=astana&q=аспирин&prescription=false&limit=50&offset=0
```

| Параметр | Тип | Описание |
|---|---|---|
| `city` | string | Город, по умолчанию `astana` |
| `q` | string | Поиск по названию (ILIKE) |
| `prescription` | bool | `true` — рецептурные, `false` — без рецепта |
| `limit` / `offset` | int | Пагинация |

Пример ответа:
```json
{
  "total": 12500,
  "limit": 50,
  "offset": 0,
  "items": [
    {
      "slug": "aspirin-500-mg",
      "name": "Аспирин 500 мг",
      "city": "astana",
      "image_url": "https://assets.i-teka.kz/...",
      "prescription_required": false,
      "pharmacy_count": 312,
      "parsed_at": "2025-06-27T10:00:00Z"
    }
  ]
}
```

#### Детали лекарства

```http
GET /drugs/{slug}?city=astana
```

Возвращает все поля включая `characteristics` (ключ–значение из вкладки «Характеристики» на сайте).

#### Аптеки с ценой

```http
GET /drugs/{slug}/pharmacies?city=astana&sort_by=price_asc&limit=50&offset=0
```

`sort_by`: `price_asc` | `price_desc` | `updated_at`

Пример ответа:
```json
{
  "total": 553,
  "limit": 50,
  "offset": 0,
  "drug": { "slug": "...", "name": "Шприц одноразовый 5 мл", ... },
  "items": [
    {
      "name": "Аптека Гиппократ",
      "address": "Астана, пр. Республики, 46",
      "price_kzt": 24,
      "is_open": true,
      "has_kaspi_red": true,
      "phones": ["+77784668420"],
      "has_delivery": true,
      "delivery_description": "Бесплатная доставка от 12000 тг.",
      "latitude": 51.177,
      "longitude": 71.424
    }
  ]
}
```

#### История цен лекарства

```http
GET /drugs/{slug}/history?city=astana
```

#### Ручной синк i-teka

```http
POST /sync/drugs/astana
```

---

## Стратегия синка i-teka и время выполнения

Каталог i-teka содержит ~30 000 лекарств на ~1000 страницах.
Полный последовательный обход всех детальных страниц занял бы **8+ часов** при
`ITEKA_REQUEST_DELAY_SECONDS=0.5`.

Поэтому синк разделён на два режима:

### Режим 1 — Каталог (8–10 мин)
```http
POST /sync/drugs/{city}/catalog
```
Сохраняет название, slug, картинку, рецептурность, количество аптек.
Достаточно для `GET /drugs` (поиск и список). **Запускай первым.**

### Режим 2 — Полный (8+ ч, в фоне)
```http
POST /sync/drugs/{city}
```
Обходит каждое лекарство и сохраняет характеристики, цены аптек, историю цен.
**Запускай на ночь.** Данные накапливаются постепенно.

### On-demand загрузка (автоматически)
Если пользователь открывает `GET /drugs/{slug}/pharmacies` для лекарства,
у которого нет данных об аптеках — бэкенд **автоматически** делает запрос к i-teka
и кэширует результат. Первый запрос занимает 3–10 секунд, все последующие — мгновенно.

### Переменные окружения для i-teka

```env
# Задержка между запросами к i-teka (по умолчанию 0.5 с — вдвое быстрее KDL)
ITEKA_REQUEST_DELAY_SECONDS=0.5
```

---

## Известные ограничения

- История цен из Chart.js графика извлекается из `<script>` тегов регулярным
  выражением; если сайт изменит формат инициализации — нужно обновить `_extract_price_history`.
- `GET /cities` возвращает только города из таблицы `clinics` (KDL), не из i-teka.
- Рейтинг и онлайн-запись фильтруются структурно, но фактически зависят от данных
  в `ld+json` разметке источника.
- On-demand загрузка блокирует HTTP-запрос на 3–10 с при первом обращении к лекарству.
  Для production можно вынести в фоновую задачу и вернуть 202 Accepted.

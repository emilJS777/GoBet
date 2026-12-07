# GoBet Scanner

Платформа агрегации спортивных котировок и поиска букмекерских арбитражных ситуаций. FastAPI + SQLite + per-event in-memory index + WebSocket UI. Не размещает ставки.

> Информационный сервис 18+. Коэффициенты могут измениться до размещения всех плеч; лимиты, валюта, комиссии и правила букмекеров должны проверяться отдельно.

## Что реализовано

- **Incremental realtime:** каждая batch-запись обновляет только связанные события/рынки; полный пересчёт базы при тике не выполняется.
- Полная замена доски `event + bookmaker`: снятые провайдером рынки удаляются сразу (`deleted`, `no_markets`, replace-board ingestion).
- Per-market opportunity cache, O(1) event index по нормализованным участникам, консервативный fuzzy fallback только внутри вида спорта.
- Browser WebSocket `/api/v1/stream`, heartbeat, reconnect и polling fallback.
- SQLite snapshots сохраняются между перезапусками; in-memory index/cache восстанавливаются при старте.
- Два live-адаптера: The Odds API (batch snapshots) и Odds-API.io (`/odds/multi` → WebSocket `lastSeq`/replay/resync).
- Динамический каталог провайдера: сотни bookmaker records, поиск, active/status, пагинация.
- Русскоязычный desktop/mobile UI: банк, AMD/USD/EUR/RUB, ROI, TTL, спорт, букмекер, рынок, все сценарии выплат, realtime-метрики.

## Рынки и корректность расчёта

Классический быстрый путь `Σ(1 / odds) < 1` используется только для полных взаимоисключающих исходов:

- Moneyline 2-way и 1X2;
- половинные тоталы и форы;
- BTTS и проверенные yes/no рынки;
- European Handicap;
- First/Last Team To Score и Team To Score N с `home/away/none`;
- Corners Race, Odd/Even, HT/FT и другие распознанные полные наборы.

Отдельный **scenario settlement engine** рассчитывает:

- Double Chance `1X / 12 / X2` — два исхода выигрывают одновременно, классическая формула неприменима;
- Draw No Bet и целые линии с возвратом;
- четвертные азиатские тоталы/форы с half-win/half-loss/half-push;
- минимальный и максимальный возврат по каждому сценарию.

Для 2–3 исходов max-min распределение находится active-set перечислением точек оптимума с Decimal. После округления ставок до 0.01 прибыль пересчитывается заново. Возможности с `settlement=refund` отличаются от гарантированной прибыли в каждом сценарии.

Unknown/incomplete markets (например, Correct Score без полного набора) пропускаются. Live `rest_of_match` и `full_match` форы не смешиваются без текущего счёта.

## Запуск

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
uvicorn app.main:app --reload
```

Открыть `http://localhost:8000`. По умолчанию загружаются явно помеченные demo-котировки.

Проверки:

```bash
pytest
node --check app/static/app.js
```

## Собственные данные без платного агрегатора

Реализованы два официальных direct collectors: **Cloudbet** и **Stake Sports Data API**. Они обращаются напрямую к букмекерам, сохраняют normalized quotes и последние raw JSON snapshots в нашей SQLite и передают изменения в realtime-движок. Платные агрегаторы не обязательны.

```bash
export CLOUDBET_API_KEY='...'
export STAKE_API_KEY='...'
export DEMO_AUTOLOAD=false
uvicorn app.main:app
```

`DEMO_AUTOLOAD=false` полностью удаляет DemoBook из активной базы. Для армянских production sites нужен разрешённый регион или официальный прямой доступ; текущий workspace получает region blocks от нескольких контор. Подробный протокол, ограничения и настройка: [docs/direct-collectors.md](docs/direct-collectors.md).

## Настоящие production-данные без API key

Добавлены `CloudbetPublicSource` и `RoobetSource`. Они используют публичные production endpoints без API key и обычный lightweight HTTP client, без Chromium. Cloudbet v7/v6 уже проверен на настоящих событиях и текущих ценах; Roobet включается только при непустом ответе и не подменяется старым snapshot.

```bash
export CLOUDBET_PUBLIC_ENABLED=true
export ROOBET_ENABLED=true
export AUTONOMOUS_COLLECTION_ENABLED=true
export COLLECTION_SOURCES='cloudbet-public,roobet'
export DEMO_AUTOLOAD=false
```

Протокол и ограничения: [docs/direct-collectors.md](docs/direct-collectors.md).

## Autonomous collection mode

Фоновый сбор включается одним master switch:

```bash
export AUTONOMOUS_COLLECTION_ENABLED=true
export COLLECTION_SOURCES='cloudbet,stake'
export COLLECTION_MAX_PARALLEL=4
export COLLECTION_SOURCE_PARALLELISM=4
```

Cloudbet и Stake скачивают competitions/fixtures параллельно и передают каждый ответ в движок по мере готовности. `DIRECT_COLLECTORS_JSON` добавляет десятки documented JSON sources конфигурацией: endpoint, mapping, env-based API key, robots/permission checks и raw snapshots. Неизвестные рынки не угадываются. Схема и пример: [docs/direct-collectors.md](docs/direct-collectors.md).

## Public sources without an aggregator key

Реализованы production collectors для **Cloudbet, BC.Game, Smarkets, Matchbook, Betsson, Shuffle, Vave, Ivibet, National Casino, Bizzo Casino, HellSpin, SlotsGem, DragonSlots, Duelbits, Betclic и Spreadex**, а также Roobet/Betby при доступности feed. Production allowlist содержит **35 реальных книг/exchanges**: предыдущие 25 плюс **Bwin, Paf, Sporting Index, BetGoodwin, Betcenter, Predict.fun, Futuur, Divvy Bet, Ladbrokes и BetOpenly**. Общие white-label protocols не означают независимое формирование цен; у каждого бренда отдельный worker, bookmaker board и raw snapshot. Все collectors работают напрямую, без `ODDS_API_IO_KEY` и без Chromium в production. Настройки находятся в `.env.example`, протоколы — в `docs/direct-collectors.md`, фактические проверки — в `docs/source-verification.md`.

## Odds-API.io: десятки букмекеров и realtime

```bash
export ODDS_API_IO_KEY='ваш_ключ'
export ODDS_API_IO_SPORTS='football,basketball,tennis'
export ODDS_API_IO_BOOKMAKERS='Vbet,1xbet,22Bet,BetWinner,MelBet,1Win'
export ODDS_API_IO_STREAM_ENABLED=true
uvicorn app.main:app
```

Список выше — пример имён, **не утверждение доступности в Армении**. Актуальный список и статусы: `GET /api/v1/bookmakers/catalog`.

При пустом `ODDS_API_IO_BOOKMAKERS` используются букмекеры, выбранные в аккаунте провайдера. Явный список разбивается по 30 имён; события — по 10 на `/odds/multi`. Тариф провайдера может ограничивать число выбранных букмекеров и WebSocket; техническая поддержка десятков не отменяет его коммерческие лимиты.

Snapshot загружается частями и сразу попадает в движок. Затем WebSocket применяет каждое обновление по `seq`; reconnect использует `lastSeq`, а `resync_required` запускает новый snapshot. Ошибки не содержат API key.

### Армения

Наличие бренда у агрегатора не подтверждает доступность конкретного домена, AMD, регистрацию из Армении или законность использования. После независимой проверки задайте только подтверждённые точные имена:

```bash
export ARMENIA_BOOKMAKERS='Vbet,Another Verified Book'
```

Они появятся в фильтре `armenia_only=true`. Подробности: [docs/providers.md](docs/providers.md).

## Внешний licensed feed

Без `INGEST_TOKEN` запись отключена. Snapshot:

```text
POST /api/v1/sources/{source}/quotes
X-Ingest-Token: ...
```

Incremental update без ожидания остальных событий:

```text
POST /api/v1/sources/{source}/quotes:incremental
X-Ingest-Token: ...
Content-Type: application/json

[{ "bookmaker":"Book A", "source_event_id":"evt-1", "sport":"tennis",
   "league":"Feed", "home_team":"Player A", "away_team":"Player B",
   "starts_at":"2027-01-15T18:00:00Z", "market":"moneyline_2way",
   "outcome":"home", "odds":"2.10", "collected_at":"2027-01-15T17:00:00Z" }]
```

`replace_boards=true` означает полную доску данного букмекера/события: всё отсутствующее в payload удаляется. Для одиночного изменения цены используйте default `false`.

## API

- `GET /api/v1/health` — состояние, stream version, processing metrics;
- `GET /api/v1/opportunities` — банк, ROI, TTL, sport/bookmaker/market filters;
- `GET /api/v1/express-picks` — подбор N матчей Vbet (live/prematch) под экспресс: итоговый коэффициент, вероятность без маржи, EV и ссылка на каждую игру;
- `GET /api/v1/events`, `GET /api/v1/bookmakers`;
- `GET /api/v1/bookmakers/catalog` — динамический provider registry;
- `POST /api/v1/refresh`, `POST /api/v1/refresh/{source}`;
- `POST /api/v1/sources/{source}/quotes` — snapshot;
- `POST /api/v1/sources/{source}/quotes:incremental` — realtime update;
- `WS /api/v1/stream` — `opportunities_changed`, heartbeat, resync;
- `/docs` — OpenAPI.

## Подбор экспрессов («Подбор экспресса»)

Вторая страница UI (`/#/express`) собирает экспресс из «нормальных» матчей линии Vbet:

- пользователь задаёт количество матчей, диапазон коэффициентов (например, 5 игр по ~1.10), live/прематч, спорт и рынок;
- нога допускается только при **полном** наборе исходов mainstream-рынка и марже книги ниже порога (`max_overround`, по умолчанию 1.30) — защитные и экзотические линии отсеиваются;
- вероятность каждой ноги нормализуется внутри полного набора исходов (маржа букмекера исключена), а вероятность экспресса — произведение независимых ног; дополнительно показываются implied-вероятность и EV;
- каждая нога содержит ссылку на матч на сайте букмекера.

Коллектор Vbet/DAZN Bet дополнительно запрашивает live-доски Swarm (`is_live=1`); live-квота выбирается первой, сбой live-запроса не трогает прематч-снимок. Коллектор **Vbet читает армянский сайт vbet.am** (общий Swarm-бэкенд с vbet.fr, site_id 277, язык сессии `rus`), поэтому ссылки в ногах экспресса ведут на матчи vbet.am; geoblock robots.txt для .am допускает сбор после независимой проверки политики (`Allow: /`).

```bash
curl 'https://gobet.app.struk.ai/api/v1/express-picks?bookmaker=Vbet&status=any&count=5&odds_min=1.05&odds_max=1.20'
```

## Производительность и ограничения

Synthetic scale benchmark (1000 quotes, 50 events): incremental median ~10.6 ms / p95 ~29.4 ms против ~554.5 ms full scan на том же окружении; ровно один affected market scan на update. Это не SLA и не provider latency. Browser test подтвердил live add/update/remove и scenario UI без JS/HTTP errors.

Production-режим текущей архитектуры — **один Uvicorn worker**: index/cache находятся в памяти процесса. Для нескольких workers нужны shared event log + Redis/PostgreSQL и единый stream consumer. Следующие этапы: cross-market correlated portfolios, stable provider participant IDs/aliases, bookmaker limits/commissions/currencies, notification workers, PostgreSQL/Redis.

Dockerfile и `strukdeploy.json` включены. Секреты не хранятся в репозитории. Архитектура: [docs/architecture.md](docs/architecture.md).

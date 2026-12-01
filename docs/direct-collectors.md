# Собственные прямые collectors — без агрегатора

GoBet может работать без `ODDS_API_KEY` и `ODDS_API_IO_KEY`. Агрегаторы — только optional adapters, а не обязательная часть системы.

## Официальные прямые источники

### Cloudbet

- Документация: https://docs.cloudbet.com/?urls.primaryName=Feed и https://github.com/Cloudbet/docs.
- Base URL: `https://sports-api.cloudbet.com/pub/v2/odds`.
- Цепочка: `/sports` → `/sports/{sport}` → `/competitions/{key}` → per-event QuoteBatch.
- `X-API-Key` берётся из заголовка запроса; ключ не пишется в errors/status/logs приложения.
- `sequence` пропускает неизменённые события. Изменённые events передаются сразу, без ожидания остальных competitions.
- Affiliate API key: официальный способ читать feed без покупки агрегированных данных; по документации Cloudbet данные могут быть cached до 1 минуты.
- Trading API key: официальный вариант для более быстрых updates; условия получения определяет Cloudbet.

```bash
export CLOUDBET_API_KEY='...'
export CLOUDBET_SPORTS='soccer,basketball,tennis'
export CLOUDBET_MAX_COMPETITIONS=20
export CLOUDBET_POLL_INTERVAL_SECONDS=60
export CLOUDBET_STREAM_ENABLED=true
```

### Stake Sports Data API

- Документация и OpenAPI: https://docs-odds-data.stake.com/ и https://docs-odds-data.stake.com/dist.yaml/dist.yaml.
- Base URL: `https://odds-data.stake.com`.
- Цепочка: `/sports` → categories → tournaments → fixtures → `/fixtures/{slug}`.
- `updatedAt` пропускает неизменённые fixtures. Полные fixture groups заменяют доску события.
- Требуется официальный `X-API-KEY`; контакт указан в документации Stake (`developers@easygo.io`).

```bash
export STAKE_API_KEY='...'
export STAKE_SPORTS='soccer,basketball,tennis'
export STAKE_MAX_TOURNAMENTS=20
export STAKE_POLL_INTERVAL_SECONDS=15
export STAKE_STREAM_ENABLED=true
```

## Собственное хранение

- Нормализованные `Quote` сохраняются в нашей SQLite.
- Последний raw JSON каждого direct endpoint сохраняется в `raw_snapshots`.
- `GET /api/v1/collectors/raw-status` показывает source/endpoint/received_at/payload_bytes, но не раскрывает ключи и не выводит тела ответов.
- Delta collectors не делают snapshot prune. Они хранят active board IDs и явно удаляют только исчезнувшие события.

## Отключение DemoBook

```bash
export DEMO_AUTOLOAD=false
```

При старте demo-source не регистрируется, а старые demo quotes удаляются из активной базы. `live_sources_enabled` становится true только после появления реальных не-demo котировок, а не просто после записи ключа в конфигурацию.

## Региональные ограничения

На дату проверки workspace имел французский egress. `sport.totogaming.am` ответил 451, Pinnacle guest API — Cloudflare 403, Marathonbet — browser challenge, SBOBET — region restriction. Мы не обходим эти ограничения. Для прямых армянских collectors нужен сервер в разрешённом регионе (желательно в Армении) или официальный прямой доступ.

Staging TotoGaming не используется как production-источник. 1xBet/22Bet query endpoints не включались из-за robots restrictions и отсутствия подтверждённого разрешения.

## Расширение списка

Новый букмекер добавляется как `QuoteSource` с `fetch_batches`/`stream_batches`, а не меняет расчётный движок. Для десятков контор запускайте независимые collectors параллельно, соблюдая rate limits и условия каждого источника. Для production с большим числом sources следующим этапом нужны выделенные collector workers и общая event log очередь.


## Autonomous collection mode

Master switch включает фоновых workers только для выбранных источников:

```bash
export AUTONOMOUS_COLLECTION_ENABLED=true
export COLLECTION_SOURCES='cloudbet,stake'
export COLLECTION_MAX_PARALLEL=4
export COLLECTION_SOURCE_PARALLELISM=4
```

- `COLLECTION_MAX_PARALLEL` — одновременно активные source workers во всём приложении.
- `COLLECTION_SOURCE_PARALLELISM` — HTTP competitions/fixtures внутри одного источника.
- `COLLECTION_SOURCES` — необязательный allowlist; пустое значение означает все настроенные источники.
- `as_completed_bounded` передаёт каждый ответ в движок сразу после готовности, не ожидая остальные запросы.
- Per-source locks исключают дублирующиеся polls; per-host locks и semaphore ограничивают нагрузку и memory/task count.
- Worker states (`idle/running/reconnecting/error/stopped`) видны в `/api/v1/sources` и UI. `/api/v1/health.collection` содержит enabled/max_parallel/active_workers.

Если master выключен, sources можно обновить вручную через `/api/v1/refresh`, но бесконечный polling/stream не запускается.

## Десятки источников через DIRECT_COLLECTORS_JSON

Для documented JSON API нового букмекера не нужен отдельный Python connector. Конфигурация содержит URL, headers/params и mapping события. Секреты задаются только как `${ENV_VAR_NAME}`, не литералом JSON.

Пример одного элемента массива (в `DIRECT_COLLECTORS_JSON` записывается компактный JSON):

```json
[
  {
    "name": "book-1",
    "bookmaker": "Bookmaker One",
    "url": "https://bookmaker.example.com/api/events",
    "headers": {"X-API-KEY": "${BOOKMAKER_ONE_KEY}"},
    "params": {"lang": "en"},
    "permission_confirmed": true,
    "respect_robots": true,
    "poll_interval_seconds": 15,
    "stream_enabled": true,
    "max_events": 100,
    "mapping": {
      "events": "events",
      "event_id": "id",
      "home": "home",
      "away": "away",
      "start": "startTime",
      "sport": "sport",
      "league": "league",
      "markets": "markets",
      "market_name": "_key",
      "outcomes": "selections",
      "outcome_name": "name",
      "odds": "price",
      "line": "line",
      "updated_at": "updatedAt",
      "market_map": {"moneyline": "moneyline_3way", "totals": "totals"},
      "outcome_map": {"1": "home", "X": "draw", "2": "away", "Over": "over", "Under": "under"}
    }
  }
]
```

Правила:

1. URL только HTTPS без userinfo; `permission_confirmed=true` обязателен.
2. Robots проверяется до первого запроса. Disallow/invalid robots останавливает collector. Для официального API условия документации всё равно проверяются отдельно.
3. `market_map` обязателен — неизвестные рынки не угадываются. `outcome_map` использует canonical outcomes движка.
4. `events`, `markets`, `outcomes` могут быть list либо object map; вложенные fields записываются как `data.event.home`.
5. Ответ ограничен 5 MB; последний JSON сохраняется в raw snapshots. Query secrets не включаются в raw endpoint/status/errors.
6. Generic source считается complete snapshot. Пустой успешный snapshot очищает только этот источник; failed snapshot сохраняет предыдущие данные.
7. Для десятков sources добавляйте элементы массива и увеличивайте parallelism постепенно с учётом rate limits и памяти, а не одновременным запуском всех запросов.

Browser scraping специально не включён в hot path: он медленнее и менее стабилен. Для сайтов без API нужен отдельный разрешённый browser adapter с ограниченным числом workers и явными селекторами; текущий режим предпочитает official/documented JSON.

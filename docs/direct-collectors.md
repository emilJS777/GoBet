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

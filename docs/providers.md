# Источники котировок и Армения

Проверка: 2026-12-01.

## Наблюдаемые данные Odds-API.io

Официальная документация: https://docs.odds-api.io/ и https://docs.odds-api.io/guides/websockets.

Публичные endpoints без ключа на дату проверки:

- `GET /v3/bookmakers` — **562 records**; при фильтре active в UI — **522**;
- `GET /v3/markets?sport=football` — **154 market definitions**.

В списке присутствуют, среди прочих, Vbet, 1xbet, 22Bet, BetWinner, MelBet, 1Win, Marathonbet и региональные варианты брендов. Это доказывает только наличие записей у провайдера.

Документированный рабочий режим:

1. `/events` → `/odds/multi` до 10 events и 30 bookmakers/request;
2. WebSocket со сжатием, `seq`, `lastSeq`, replay, `deleted/no_markets`, full-board replacement;
3. reconnect/resync при необходимости.

Тарифы могут ограничивать число выбранных букмекеров и WebSocket доступ. Нужно проверить конкретный аккаунт; код не обходит тарифные ограничения.

## Что не подтверждено

- Регистрация и доступность каждого бренда для пользователей из Армении.
- Соответствие международного бренда конкретному армянскому домену/лицензии.
- AMD, одинаковые линии/правила и лимиты на армянском сайте.
- Прямой публичный odds API TotoGaming.
- Покрытие Vbet.am страницей Vbet UK/Ireland другого агрегатора.

Поэтому `armenia_availability=unverified` является default. `ARMENIA_BOOKMAKERS` предназначен только для независимо проверенных точных provider names и не меняет provider feed.

## Проверка перед покупкой/подключением

1. Получить список bookmakers на собственном аккаунте и сравнить точные домены.
2. Проверить регистрацию из Армении и условия данных/местное законодательство.
3. Измерить provider → app latency, пропуски, `updatedAt`, suspended markets.
4. Проверить нужные рынки, периоды, live basis и stable IDs.
5. Проверить лимиты, валюту, max stake и settlement у букмекера.

## Другие источники

- The Odds API: batch адаптер реализован, но live ответ не проверялся без ключа.
- OddsRelay Vbet page: https://oddsrelay.io/bookmakers/vbet — указано UK/Ireland, не Армения.
- Universal licensed feed: защищённый snapshot/incremental endpoint для официального партнёрского потока.


## Прямые официальные collectors добавлены после проверки

- Cloudbet Feed API: https://docs.cloudbet.com/?urls.primaryName=Feed — реализован direct source с sequence/delta и raw snapshots.
- Stake Sports Data API: https://docs-odds-data.stake.com/ — реализован direct source с updatedAt/delta и raw snapshots.
- Официальные ключи букмекеров требуются, но покупать агрегированный фид не нужно. Реальный production ответ без ключей не проверялся: Cloudbet без ключа возвращает 401.
- TotoGaming production: HTTP 451 в регионе workspace; staging не считается live-источником.
- Pinnacle guest API: Cloudflare 403; официальный bespoke API доступен по заявке/на своих условиях.


## Public production verification

- Cloudbet public v7/v6 returned real Coventry City v Ipswich Town, Liverpool v Sunderland AFC and other current events. Normalized service result: 269 quotes / 3 events, `live_sources_enabled=true`, no API key.
- Cloudbet v7 Bet Builder prices are deliberately excluded from arbitrage; only v6 single-market selections are used.
- Roobet public Betby feed returned real compact prices and `/markets/en` definitions, but later returned `version: 0, events: {}`. No cached snapshot is presented as live.

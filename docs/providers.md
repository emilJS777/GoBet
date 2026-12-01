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

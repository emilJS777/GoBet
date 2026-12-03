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


## Public production collectors without API key (verified)

### Cloudbet public v7/v6

- Discovery: `https://www.cloudbet.com/sports-api/v7/competitions/{competitionKey}?include=events&include=events.bets&locale=en`.
- Event prices: `https://www.cloudbet.com/sports-api/c/v6/sports/events/{eventId}?entities=all&locale=en`.
- `v7 bets` are Bet Builder combinations and are not used as arbitrage legs. Only normal `v6 markets/submarkets/selections` are ingested.
- Duplicate submarkets are resolved by latest `sequence`; general ingestion also deduplicates by `collected_at`.
- Verified production: 269 current quotes / 3 events after deduplication, no API key. This is the recommended current Cloudbet source and does not use `sports-api.cloudbet.com/pub/v2/odds` credentials.

Enable:

```bash
export CLOUDBET_PUBLIC_ENABLED=true
export CLOUDBET_PUBLIC_COMPETITIONS='soccer-england-premier-league,soccer-spain-laliga,soccer-france-ligue-1'
export CLOUDBET_PUBLIC_MAX_EVENTS=50
export CLOUDBET_PUBLIC_POLL_INTERVAL_SECONDS=15
export CLOUDBET_PUBLIC_STREAM_ENABLED=true
```

### Roobet public Betby feed

- Prematch: `https://api-g-c7818b61-607.sptpub.com/api/v4/prematch/brand/{brandId}/en/{feedId}`.
- Market definitions: `https://api-g-c7818b61-607.sptpub.com/api/v3/descriptions/brand/{brandId}/markets/en`.
- `desc` supplies participants and scheduled start; `/markets/en` supplies authoritative market type/outcome IDs. Unknown and Combo/CorrectScore markets are skipped.
- The source has also returned `version: 0, events: {}` during testing. It is not replaced by cached data: Roobet quotes appear only after a real non-empty response.

```bash
export ROOBET_ENABLED=true
export ROOBET_BRAND_ID='2186449803775455232'
export ROOBET_FEED_ID='3592261239572'
export ROOBET_MAX_EVENTS=100
export ROOBET_POLL_INTERVAL_SECONDS=15
export ROOBET_STREAM_ENABLED=true
```

For both public sources set `AUTONOMOUS_COLLECTION_ENABLED=true` and `DEMO_AUTOLOAD=false` after the real response is confirmed.


## More verified public production sources

- **Smarkets Exchange** — `api.smarkets.com/v3/events` + `/markets/{id}/contracts` + `/markets/{id}/quotes`. `bids` are basis-point probabilities; back odds = `10000 / bids[0].price`.
- **Matchbook Exchange** — `api.matchbook.com/edge/rest/events?sport-ids=...`. Decimal back prices, Match Odds/Total/Handicap and other markets.
- **Betsson** — `velsv-bson-ssb-pr.betsson.fr/services/content/get` with `eventGroup`. `externalreference` uses Betby IDs. `latestprices` contains fractional profit; decimal odds = `1 + fraction`.
- **Shuffle** — `main-api/graphql/sports/graphql-sports`, `GetSportsContentHomePage`. GraphQL odds are `oddsNumerator / oddsDenominator` and use Betby type IDs.
- **BC.Game** — Betby `api-k-c7818b61-623.sptpub.com` with the same compact schema as Roobet and authoritative `/markets/en`.

These are real production responses without an aggregator key. Sources are enabled independently and run in the same bounded incremental engine.

### Vave, Ivibet, National Casino, Bizzo Casino, HellSpin, SlotsGem и DragonSlots

- Семь отдельных bookmaker sources используют публичный `https://platform.<brand>/api/event/list` с `sportId_eq=1`, `status_in=0` и `relations=odds,league,competitors`.
- Это общий технологический протокол платформы, **не платный агрегатор GoBet**. Каждый бренд имеет свой endpoint, worker, bookmaker label, event board и raw snapshot. White-label бренды могут давать одинаковые цены; это не утверждение о независимом формировании линии.
- Проверенные numeric market IDs: 1X2 `621`, Double Chance `545`, totals `289/1286/1090`, Asian handicap `557/1091`, Draw No Bet `868`, Odd/Even `503`, BTTS `589`. Набор outcomes обязан быть полным и active; остальные рынки пропускаются. Перед первым запросом событий каждый collector сверяет market/outcome IDs с `market-descriptions/get-all-markets` и `get-all-outcomes`; несоответствие останавливает источник, а не искажает котировки.
- Время API интерпретируется как UTC, prices уже decimal. Response limit — 8 MB, default — 10 events на источник каждые 30 секунд.
- Во время проверки каждый endpoint вернул реальные production events/quotes. Ivibet, например, дал Coventry home `2.49`, тогда как Vave — `2.44`.

```bash
export VAVE_ENABLED=true
export IVIBET_ENABLED=true
export NATIONAL_CASINO_ENABLED=true
export BIZZO_ENABLED=true
export HELLSPIN_ENABLED=true
export SLOTSGEM_ENABLED=true
export DRAGONSLOTS_ENABLED=true
export COLLECTION_SOURCES='cloudbet-public,smarkets,matchbook,betsson,shuffle,vave,ivibet,national-casino,bizzo,hellspin,slotsgem,dragonslots'
```

Parimatch.now не включён: его `robots.txt` содержит `User-agent: *; Disallow: /`. 20Bet не включён из-за `Disallow: /api/`; Bovada и Sportsbet.io вернули region/access blocks. Эти ограничения не обходятся.


## Rate limiting in production

- Matchbook page size is capped at 20 events to keep the response small and avoid the 5 MB guard.
- Smarkets uses at most 5 events / 5 markets and a 60-second poll interval to avoid HTTP 429. Other collectors use shorter intervals only where the provider allows them.


## Ссылки на конкретные события

`Quote.url` обязан вести на event-detail страницу, а не на общий sportsbook. Если обязательных provider IDs/slugs нет, URL остаётся `None`; домашняя страница не подставляется как ложная замена.

- **Cloudbet:** `/en/sports/{sport}/{competition-slug}/{event-id}`.
- **Matchbook:** `/events/{event-id}`; сайт затем сам canonical-redirect разворачивает полный event slug.
- **Betsson:** `/fr/competitions/football/{league}/{home}-vs-{away}?competition_id={idfotournament}&match_id={idfoevent}`.
- **Shuffle:** `/sports/{sport}/{category.slug}/{competition.slug}/{fixture.slug}`.
- **Smarkets:** использует provider `full_slug` без изменений.
- **Vave / Ivibet / National Casino / Bizzo / HellSpin / SlotsGem / DragonSlots:** `/en/prematch/football/{leagueId}-{leagueSlug}/{eventId}-{eventSlug}`.

В UI ссылки есть и в плечах арбитража, и в панели «Текущие котировки». Browser verification подтвердил реальные event pages для Cloudbet, Matchbook, Betsson, Shuffle и Vave. Некоторые бренды (например Ivibet, Bizzo, SlotsGem, DragonSlots) могут показать региональное ограничение; GoBet не обходит его.


## Duelbits и Betclic — дополнительные независимые протоколы

### Duelbits / Betradar

- Public discovery: `/ws/betradar/homepage/events`; full event markets: `/ws/betradar/events/{match}/tabs/markets`.
- Numeric IDs используются только вместе с обязательной проверкой имени группы: `1=1x2`, `10=Double chance`, `11=Draw no bet`, `16=Handicap`, `18=Total`, `26=Odd/even`, `29=Both teams to score`. Несовпадение имени останавливает market.
- Totals проверяются по одинаковой линии в Over/Under. Для форы home line берётся из знакового имени home outcome и обязана быть противоположной away line; `specifier` знак не угадывается.
- Допускаются только `state=upcoming`, `status=not_started`, `marketCount >= 5`, `regular_play`, active markets/outcomes и decimal odds > 1. Это отсекает события, у которых `tabs/markets` пока пуст. Response limit — 5 MB, два event requests одновременно, полная замена каждой board.
- Event URL: `/en/sportsbook/soccer/match/{numeric-id}-{home}-vs-{away}`.

### Betclic / SSR HTML

- Используется только разрешённый `https://www.betclic.fr/` без query string. Robots `Disallow: /*?*` соблюдается, hidden API не вызывается.
- Домашняя страница используется только для discovery полных `a.cardEvent`. Для каждого события отдельно загружается его detail HTML: `matchDateUtc` даёт точный UTC, а `mainSelections` — текущие Home/Draw/Away. Пустая локальная дата карточки и часовой пояс больше не используются для расчёта времени. Усечённые `topMultipleCard` и другие markets игнорируются.
- Decimal comma преобразуется в Decimal. Время Today/Demain принимается как UTC после сверки одних и тех же матчей с Cloudbet/Betsson; остальные calendar forms пропускаются, а не угадываются.
- `source_event_id` — `data-match-id`; ссылка на событие берётся дословно из card `href`, включая уникальный `m...` ID.

N1Bet не включён: его prematch discovery требует query string, запрещённый robots, а path-only `/matches` возвращает завершённые события.


## Spreadex fixed odds

- Public model API: `coupon.panel:10047` для Premier League и `coupon.panel.items.fo:10047/66` для Match Result.
- Берутся только fixed-odds selections (`allowSpBets=false`, `onlySpBets=false`, `isLinebet=false`, `status=210002`, `viewableOnline=1`, upcoming `inPlayStatus=S`). Spread markets не смешиваются с fixed odds.
- Decimal price = `1 + numerator / denominator` и вычисляется через Decimal. Home/away определяются по `teamKit.team1Name/team2Name`, draw — по `team=null`; неполные boards пропускаются.
- `pricingPageId` — source event ID. Событийный URL: `/sports/en-GB/spread-betting/football/{league}/{event}/fo/p{pricingPageId}`.

## Canonical arbitration keys

Softlabs 1X2 нормализуется в `moneyline_3way`, Double Chance — в `home_draw/home_away/draw_away`. SQLite migration v2 удаляет старые `h2h` и неcanonical Double Chance только для affected Softlabs sources. Это предотвращает разделение одного рынка на разные cache keys и отбраковку валидных исходов движком.



## Десять дополнительных production-источников

### Polymarket

- Gamma discovery: `https://gamma-api.polymarket.com/events?closed=false&tag_slug=soccer&order=volume24hr`.
- Только main soccer events с тремя binary `sportsMarketType=moneyline` markets: home/draw/away.
- Decimal odds = `1 / bestAsk` для Yes token. `outcomePrices`, midpoint и `lastTradePrice` не используются. Минимальный ask дополнительно сверялся с `https://clob.polymarket.com/book?token_id=...`.
- URL: `https://polymarket.com/event/{eventSlug}`.

### Winamax

- Публичный UOF Socket.IO polling: handshake → `40` → one-shot `42["m",{"route":"home"}]`; WebSocket upgrade и Chromium не нужны.
- Только `sportId=1`, `status=PREMATCH`, `mainBetId` с `marketId=1`, `template=3way`, `specialBetValue=type=prematch` и три доступных `1/x/2` outcomes.
- URL: `https://www.winamax.fr/paris-sportifs/match/{matchId}`.

### SX Bet

- Разрешённый SSR `/soccer/english-premier-league/1X2`, script `__NEXT_DATA__`.
- Только `TEAM_ONE_1X2`, `TIE_1X2`, `TEAM_TWO_1X2` в режиме CLOB. Отсутствующий ask не восстанавливается и не заменяется другим полем.
- Для `bestOddsOutcomeTwo`: `probability = value / 1e18`, decimal odds = `100 / (100 - probability)`.
- URL: `https://sx.bet/soccer/english-premier-league/event/{eventId}/1X2`.

### Maxbet

- Public `GET /restapi/offer/en/top/mob` с обычным идентифицирующим `GoBetCollector` client. Отдельный `PUT /restapi/offer/en/matchMapForTipTypes` использовался для сверки 1X2.
- Только `sport=S`, `status=0`, `blocked=false`, полный набор decimal `odds.1/2/3 → home/draw/away`.
- URL содержит `leagueId`, `matchId` и командный slug. `/robots.txt` сейчас возвращает Angular index вместо robots-директив; это обрабатывается как отсутствующий robots file, а не как разрешение обходить блокировки.

### 20Bet

- Отдельный бренд на уже проверенном Softlabs protocol: `https://platform.20bet.com/api/event/list` и authoritative market/outcome definitions.
- Используются те же fail-closed mappings, что Vave: 1X2, Double Chance, DNB, totals, Asian handicap/totals и BTTS. Неполные/unknown boards пропускаются.
- URL: `/en/prematch/football/{leagueId}-{slug}/{eventId}-{slug}`.

### Unibet

- Только разрешённые SSR pages `/paris-tous-sports` и `/paris-football/...`. Закрытые robots `/services-api/` и `/lvs-api/` не вызываются.
- Discovery содержит event links; detail `serverApp-state` даёт `parsedStart`, `sportCode=FOOT`, участников и основной `WIN_DRAW_WIN` (`marketTypeId=1`, `periodId=100`, `period=90 Mins`).
- Только не hidden и не suspended outcomes. Максимум 10 detail pages, два одновременных запроса, poll 60 seconds.

### PMU

- Публичный Kambi flow: landing layout → event IDs → `eu.offering-api.kambicdn.com/offering/v2018/pmusportsfr/betoffer/event/{ids}`.
- Только `FOOTBALL`, `NOT_STARTED`, main Full Time `criterion.id=1001159858`, `betOfferType.id=2` и `OPEN` outcomes `OT_ONE/OT_CROSS/OT_TWO`.
- Kambi integer price делится на 1000 (`1240 → 1.240`). Event URL строится из локализованных `path.name` и participant names, которые совпадают с реальными PMU routes.

### Vbet и DAZN Bet

- Два отдельных бренда используют публичный BetConstruct Swarm `wss://swarm-2.vbet.fr/` с разными `site_id`: Vbet `277`, DAZN Bet `18766873`.
- Один bounded connection на poll, `subscribe=false`; после получения promoted Soccer snapshot соединение закрывается. Браузер в collector не используется. Generator завершается после poll+pause, чтобы per-host lock освобождался и оба бренда могли работать по очереди на одном Swarm host.
- Только prematch `P1XP2` (`P1/X/P2`) с совпадающими именами команд и полным активным набором цен. Live и blocked games пропускаются.
- Vbet URL: `/paris-sportifs/match/Soccer/{region}/{competitionId}/{gameId}`; DAZN Bet: `/sports/match/...`. Общий protocol не является утверждением о независимой линии.

### Genybet

- Разрешённый SSR `sport.genybet.fr/football/angleterre/premier-league?channel=WEB` содержит Nuxt state с event `id/url/start` и основным `Qui va gagner le match ?`.
- Provider JavaScript **не выполняется**. Текстовый parser только разбирает balanced blocks и primitive IIFE aliases для `status`/`isEmptyChoice`; цена берётся из литерального `oddsDisplay`.
- Неизвестный alias, пустая/неполная цена, suspended/empty outcome или несовпадение команд отклоняет событие. URL: `/evenement/{id}-{slug}`.

Virgin Bet и LiveScore Bet исследовались, но не подключены: `gateway.virginbet.com/robots.txt` и `gateway-uk.livescorebet.com/robots.txt` содержат `User-agent: *; Disallow: /`. Их gateway data не используется.

## Десять дополнительных production collectors — 3 декабря 2026

Все источники ниже включены отдельными `*_ENABLED` настройками и не требуют платного агрегатора. Ответы ограничены по размеру, сохраняются в `raw_snapshots`, передаются per-event `QuoteBatch`; снятые события удаляются через board replacement. Названия рынков и исходов проверяются до создания quote. Общий протокол нескольких брендов не является доказательством независимого формирования цены.

| Source | Production protocol и проверенный mapping | Event-detail URL |
|---|---|---|
| **Bwin** | `www.bwin.fr/fr/sports/api/widget/widgetdata`, widget `upcominggrid`; только Football PairGame, main RegularTime 3way, visible options. Draw определяется по `optionTypes=["Draw"]`, decimal `price.odds`. | `/fr/sports/tournois/{slug}-{providerId}` |
| **Paf** | Kambi coupon `coupon/v2018/paf/coupon/1679.json` для discovery и `offering/v2018/paf/betoffer/event/{ids}`; только main full-time 1X2, `OT_ONE/OT_CROSS/OT_TWO`, `OPEN`, integer odds `/1000`. | `https://www.paf.fi/en/vedonlyonti#event/{id}` |
| **Sporting Index** | Публичная fixed-odds модель `sports/model/api/SubscribeModel`; только Match Result, active viewable selections, decimal `1 + numerator/denominator`. | `/sports/en-GB/spread-betting/football/{league}/{event}/fo/p{pricingPageId}` |
| **BetGoodwin** | Публичный WAMP `sportsapi.betgoodwin.co.uk/v2`, operator `4124`, `initialDump` текущего UTC-day upcoming topic. Только Football `statusId=1`, future start, `displayKey=b69_ep3`, `eventPartId=3`, ровно три active outcomes/offers. | `/en/sport/match/{matchId}` |
| **Betcenter** | Тот же разрешённый WAMP protocol, operator `4603`, language `nl`; используется стабильный `displayKey=b69_ep3`, а не локализованное имя рынка. Origin повторяет публичный browser flow. | `/sports/match/{matchId}` |
| **Predict.fun** | Разрешённый SSR RSC `/markets/sports` для metadata и public WebSocket `predictTopOfBook/{marketId}`; только soccer `SPORTS_MONEYLINE`, `REGISTERED`, trading enabled, future start. Используется только `bestAsk`, decimal odds `1 / ask`, никаких midpoint/last-trade prices. | `/market/{category_id}` |
| **Futuur** | `api.futuur.com/v1.5/questions/` и order book с `currency_mode=real_money`, `position=long`; только `real_currency_available`, active outcomes и минимальный ask. Play-money не читается и не смешивается с реальными деньгами. | `/q/{questionId}/{slug}` |
| **Divvy Bet** | `api.divvy.bet/games`; только pending non-live games, active moneyline outcomes `betTypeId 0/1/2` и decimal odds. | `/games?gameId={id}&take=1` (provider JSON detail) |
| **Ladbrokes** | `prematch-homepage-service/sport-schedule/services/prematch-homepage/next` с публичными `x-eb-*` headers; только non-live `MATCH RESULT`, resultCode `1/2/3`, `oddValue/100`. | `/en/sports/#!/calcio/{competition}/{aliasUrl}` |
| **BetOpenly** | `api.betopenly.com/v1/events/GAME/upcoming-preview`; только Soccer с полными OVER/UNDER и full-game total line. P2P profit multiplier преобразуется как decimal `1 + value`. | `/v1/events/GAME/upcoming-preview?eventId={uuid}` |

Пример production-конфигурации после отдельной проверки ответов:

```bash
export DEMO_AUTOLOAD=false
export AUTONOMOUS_COLLECTION_ENABLED=true
export COLLECTION_MAX_PARALLEL=35
export COLLECTION_SOURCE_PARALLELISM=2
export COLLECTION_SOURCES='cloudbet-public,smarkets,matchbook,betsson,shuffle,duelbits,betclic,spreadex,vave,ivibet,national-casino,bizzo,hellspin,slotsgem,dragonslots,polymarket,winamax,sx-bet,maxbet,20bet,unibet,pmu,vbet,genybet,daznbet,bwin,paf,sporting-index,betgoodwin,betcenter,predict,futuur,divvy,ladbrokes,betopenly'
```

Не включались источники с CAPTCHA/Cloudflare/Vercel challenge, HTTP 451, `robots.txt Disallow: /`, authentication-only feeds или неподтверждённым event mapping. Такие ответы не обходятся и не подменяются demo/cached quotes.

### Maxbet freshness recovery

The previous `top/mob` response became basketball-only. The collector now follows the official public football navigation: `categories/top/gl?tag=Top_lige` discovers up to eight soccer leagues, then `sport/S/league/{id}/mob` supplies upcoming matches. Only `sport=S`, `status=0`, unblocked events with complete `1/2/3` decimal 1X2 prices are accepted. This avoids treating an empty or different-sport response as a valid football snapshot.

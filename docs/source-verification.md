# Проверка десяти дополнительных источников — 2 декабря 2026 UTC

Это point-in-time evidence, а не обещание неизменного количества событий или цен. Все перечисленные quotes получены из настоящих production responses; DemoBook и synthetic events не использовались.

## Реальные fetch()

| Source | Quotes | Events | Пример независимой проверки |
|---|---:|---:|---|
| Polymarket | 21 | 7 | Newcastle 2.4390 / 3.8462 / 2.9412 = `1 / bestAsk`; отдельный CLOB check также подтвердил Brentford asks 0.25 / 0.27 / 0.49 |
| Winamax | 51 | 17 | Chelsea 1.50 / 4.40 / 4.80 из UOF `mainBetId`, `1/x/2` |
| SX Bet | 6 | 2 | Chelsea–Liverpool 3.076923 / 3.940887 / 2.203857 по формуле executable side |
| Maxbet | 33 | 11 | Chelsea 1.64 / 4.30 / 5.10; совпадает с `matchMapForTipTypes` |
| 20Bet | 818 | 10 | Полные 1X2, Double Chance, DNB, totals, Asian handicap/totals и BTTS после definitions validation |
| Unibet | 24 | 8 | Maccabi Haifa 2.45 / 3.45 / 2.10 из detail SSR `WIN_DRAW_WIN` |
| PMU | 48 | 16 | Liverpool 1.24 / 5.10 / 8.50 из Kambi integer prices `1240/5100/8500 → /1000` |
| Vbet | 51 | 17 | Chelsea 1.46 / 3.62 / 4.20 из Swarm `P1XP2` |
| Genybet | 54 | 9 | Chelsea 1.52 / 4.20 / 4.80 из SSR `oddsDisplay` |
| DAZN Bet | 51 | 17 | Manchester City 1.53 / 3.75 / 4.60 из Swarm `P1XP2` |

Повторный запуск завершился с exit code 0 для всех десяти sources. Для каждого source была открыта одна фактическая event-detail URL из полученных quotes; все десять вернули HTTP 200. Polymarket использует provider slug в URL, остальные sample URLs содержат provider numeric/public event ID.

Полный regression suite после реализации: **119 passed**. Перед deploy отдельно выполняются `pytest`, `node --check app/static/app.js`, `git diff --check`, production API counts и browser clicks. Нулевое количество арбитражных возможностей не корректируется искусственно.

## Десять дополнительных источников — 3 декабря 2026 UTC

Это отдельный point-in-time прогон реальных production `fetch()` после реализации collectors. В таблице `events` означает provider event/board IDs; у Predict.fun три binary moneyline boards относятся к одному событию. Числа не являются гарантией будущего количества событий или неизменных цен.

| Source | Quotes | Events/boards | Пример свежей проверки |
|---|---:|---:|---|
| Bwin | 30 | 10 | Tottenham 1.68 / 3.30 / 4.00; `/fr/sports/tournois/tottenham-hotspur-fulham-2:7917599` |
| Paf | 60 | 20 | Villarreal 1.12 / 7.00 / 10.50; Kambi integer odds `/1000` |
| Sporting Index | 63 | 21 | Tottenham 1.75 / 3.70 / 4.75; fixed-odds `1 + numerator/denominator` |
| Divvy Bet | 51 | 20 | Miami Heat 1.19 / 4.66; `/games?gameId=5945934&take=1` |
| BetOpenly | 28 | 14 | River Plate–Independiente totals 2.0886 / 1.9186; `1 + profit multiplier` |
| Futuur | 21 | 7 | Grêmio–Palmeiras real-money best asks 1.470588… / 3.571428… / 5.263157… |
| Ladbrokes | 30 | 10 | Lyngby–Nordsjaelland 4.70 / 4.10 / 1.63; schedule `oddValue/100` |
| Predict.fun | 3 | 3 boards | Tottenham 1.851851… / 3.703703… / 4.761904… из WebSocket `bestAsk` |
| BetGoodwin | 24 | 8 | Lyngby–Nordsjaelland 4.60 / 3.90 / 1.5714285; upcoming WAMP initial dump |
| Betcenter | 24 | 8 | CD Calvia–CF Soller 2.07 / 3.60 / 3.05; localized `b69_ep3` market |

Для каждого source получены provider event IDs и detail URLs в самих quotes; homepage не используется как замена. Полный regression suite после добавления collectors: **134 passed**. Следующие обязательные проверки перед выпуском: direct provider-vs-production comparisons, raw SQLite snapshots, bounded worker health, production API counts и desktop/mobile browser clicks. Нулевое число арбитражных возможностей не корректируется искусственно.

### Maxbet recheck

The production feed was independently rechecked after it showed zero quotes. The old `top/mob` response contained basketball only; the official football category/league flow returned **60 real quotes / 20 events**, including Tottenham `1.82 / 3.70 / 4.60` and `/en/sport-betting/football/S/england-premier-league/152506/special/tottenham-v-fulham/24468728`. No stale Maxbet quotes were retained as a substitute for the empty feed.

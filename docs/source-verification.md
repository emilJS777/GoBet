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

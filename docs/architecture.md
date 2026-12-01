# GoBet Scanner — realtime architecture

## Цель

Каждое изменение котировки быстро и корректно превращается в актуальное состояние вилки. Нельзя ждать остальные события, смешивать разные рынки или использовать исчезнувшую у букмекера цену.

## Поток данных

```text
REST snapshot chunk / provider WebSocket / licensed incremental feed
                              ↓
                    QuoteBatch (per board)
                              ↓
               SQLite transaction + RealtimeQuoteIndex
                              ↓
                 affected (event, market, period, line)
                              ↓
             classic fast path OR scenario settlement engine
                              ↓
                    per-market opportunity cache
                              ↓
              UpdateBroker → browser WS → cached REST read
```

## Правила консистентности

1. **Board = source + bookmaker + source_event_id.** Provider `updated` заменяет всю доску. Merge запрещён: отсутствующая линия считается снятой.
2. `deleted` и `no_markets` создают пустую board replacement. Кэш затронутого рынка удаляется в той же последовательности обработки.
3. Snapshot не очищает источник в начале. Бatches применяются сразу; `prune_source` выполняется только после полного успешного snapshot. Ошибка сохраняет последние валидные данные.
4. Входы сериализуются коротким ingestion lock; независимые источники скачиваются параллельно.
5. SQLite переживает restart. При старте строятся index и cache; рабочий режим — один процесс/worker.
6. Provider WebSocket хранит max `seq`, reconnect передаёт `lastSeq`; `resync_required` вызывает snapshot. Ключ не попадает в error/status/log strings приложения.

## RealtimeQuoteIndex

- `quote_key → event_key`;
- `board → quote keys`;
- `(sport, normalized_home, normalized_away) → event states`;
- conservative fuzzy matching только при отсутствии exact candidate и только внутри спорта;
- `event + market + period + normalized_line` — единица пересчёта;
- quote counter O(1), подробные метрики batches/scans/last/max processing ms.

## Расчёт

Classic exhaustive mutually exclusive markets используют inverse-sum fast path. Для сложных рынков каждая ставка имеет payoff `(win_fraction, push_fraction)` на сценарий:

```text
return(s) = Σ stake[i] × (win_fraction[i,s] × odds[i] + push_fraction[i,s])
```

Для 2–3 selections active-set enumeration находит максимум минимального return. Допускаются только портфели без убытка во всех учтённых сценариях. `refund` означает минимум = банк и возможную прибыль в другом сценарии; это не то же самое, что гарантированный положительный ROI.

После largest-remainder округления суммы ставок до 0.01 все сценарии пересчитываются с консервативным округлением выплат вниз. UI показывает риск, если округление убрало безубыточность.

## Почему не «все рынки подряд»

Correct Score, частичные наборы и неизвестные shapes не имеют доказанной полноты исходов — они пропускаются. Cross-market correlated arbitrage (например, ML + Double Chance + Spread в одном score scenario space) требует общего settlement graph и не выдаётся за уже реализованную функцию. Live rest/full-match handicaps разделены.

## Масштабирование после single-worker MVP

1. PostgreSQL quote/event store и миграции.
2. Redis Streams/NATS как durable provider event log, один consumer на partition.
3. Stable canonical event IDs + curated aliases.
4. WebSocket broadcast service вместо in-process broker.
5. Лимиты, валюты, комиссии, правила settlement и max-stake aware optimizer.
6. Notifications вне hot path.


## Autonomous collection scheduler

- Master `AUTONOMOUS_COLLECTION_ENABLED` запускает stream workers только для allowlist/configured sources.
- Глобальный semaphore ограничивает активных workers, per-host locks исключают конкуренцию по одному источнику, а per-source locks — повторные poll циклы.
- `as_completed_bounded` внутри Cloudbet/Stake ограничивает HTTP fan-out и выдаёт результат по мере готовности.
- Generic JSON sources подключаются декларативно; mapping валидируется, robots/permission обязателен, payload ограничен, raw endpoint очищается от query secrets.
- Delta sources не используют snapshot prune; complete sources удаляют отсутствующие записи только после полного успешного цикла.

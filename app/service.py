from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from .arbitrage import ArbitrageEngine
from .sources.errors import RetryAfterError
from .models import Board, Opportunity, Quote, QuoteBatch, board_of, quote_key
from .realtime import AffectedKey, RealtimeQuoteIndex, UpdateBroker
from .repository import QuoteRepository
from .sources.base import QuoteSource

CacheKey = tuple[str, str, str, str]


class ScannerService:
    def __init__(self, repository: QuoteRepository, sources: list[QuoteSource], max_quote_age_seconds: int = 300, collection_max_parallel: int = 4, collection_enabled: bool = False):
        self.repository = repository
        self.sources = {source.name: source for source in sources}
        self.engine = ArbitrageEngine()
        self.max_quote_age_seconds = max_quote_age_seconds
        self.index = RealtimeQuoteIndex(repository.all_quotes())
        self.broker = UpdateBroker()
        self._cache: dict[CacheKey, Opportunity] = {}
        self._event_cache: dict[str, set[CacheKey]] = defaultdict(set)
        self._ingest_lock = asyncio.Lock()
        self._source_locks = {name: asyncio.Lock() for name in self.sources}
        self._collection_semaphore = asyncio.Semaphore(max(1, collection_max_parallel))
        self._host_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._stream_states: dict[str, dict] = {}
        self._external_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.max_collection_parallel = max(1, collection_max_parallel)
        self.collection_enabled = collection_enabled
        self.metrics = {
            "batches_processed": 0,
            "quotes_processed": 0,
            "market_scans": 0,
            "last_processing_ms": 0.0,
            "max_processing_ms": 0.0,
            "last_update_at": None,
        }
        self._rebuild_cache()

    def _rebuild_cache(self) -> None:
        for event in self.index.all_events():
            for key in self.index.market_keys(event.key):
                self._recalculate((event.key, key))

    def _recalculate(self, affected: AffectedKey) -> None:
        event_key, key = affected
        cache_key: CacheKey = (event_key, *key)
        event = self.index.event(event_key)
        quotes = self.index.quotes_for_market(event_key, key)
        opportunity = None
        if event and quotes:
            opportunity = self.engine.scan_market(
                event, key[0], key[1], quotes,
                bank=Decimal("1000"), min_roi=Decimal(0),
                max_age=timedelta(seconds=self.max_quote_age_seconds),
                now=datetime.now(UTC),
            )
        self.metrics["market_scans"] += 1
        if opportunity:
            self._cache[cache_key] = opportunity
            self._event_cache[event_key].add(cache_key)
        else:
            self._cache.pop(cache_key, None)
            self._event_cache[event_key].discard(cache_key)
            if not self._event_cache[event_key]:
                self._event_cache.pop(event_key, None)

    def _recalculate_many(self, affected: set[AffectedKey]) -> None:
        for item in affected:
            self._recalculate(item)

    @staticmethod
    def _deduplicate_quotes(quotes) -> list[Quote]:
        unique: dict[tuple[str, ...], Quote] = {}
        for quote in quotes:
            key = quote_key(quote)
            if key not in unique or quote.collected_at >= unique[key].collected_at:
                unique[key] = quote
        return list(unique.values())

    async def apply_batch(self, batch: QuoteBatch) -> dict:
        started = time.perf_counter()
        batch = QuoteBatch(
            quotes=tuple(self._deduplicate_quotes(batch.quotes)),
            replace_boards=batch.replace_boards,
            clear_boards=batch.clear_boards,
        )
        async with self._ingest_lock:
            if batch.replace_boards:
                boards: dict[Board, list[Quote]] = {board: [] for board in batch.clear_boards}
                for quote in batch.quotes:
                    boards.setdefault(board_of(quote), []).append(quote)
                self.repository.replace_boards(boards)
                affected: set[AffectedKey] = set()
                for board, quotes in boards.items():
                    affected |= self.index.replace_board(board, quotes)
            else:
                self.repository.upsert_quotes(batch.quotes)
                affected = self.index.upsert(list(batch.quotes))
            self._recalculate_many(affected)
            elapsed = (time.perf_counter() - started) * 1000
            self.metrics["batches_processed"] += 1
            self.metrics["quotes_processed"] += len(batch.quotes)
            self.metrics["last_processing_ms"] = round(elapsed, 3)
            self.metrics["max_processing_ms"] = round(max(self.metrics["max_processing_ms"], elapsed), 3)
            self.metrics["last_update_at"] = datetime.now(UTC).isoformat()
            message = self.broker.publish({
                "type": "opportunities_changed",
                "events": sorted({event_key for event_key, _ in affected}),
                "affected_markets": len(affected),
                "processing_ms": round(elapsed, 3),
                "time": datetime.now(UTC).isoformat(),
            })
            return {
                "quote_count": len(batch.quotes),
                "affected_markets": len(affected),
                "processing_ms": round(elapsed, 3),
                "version": message["version"],
            }

    async def _batches(self, source: QuoteSource):
        if hasattr(source, "fetch_batches"):
            async for batch in source.fetch_batches():
                yield batch
            return
        quotes = await source.fetch()
        boards: dict[Board, list[Quote]] = defaultdict(list)
        for quote in quotes:
            boards[board_of(quote)].append(quote)
        for board_quotes in boards.values():
            yield QuoteBatch(tuple(board_quotes), replace_boards=True)

    async def _refresh_one(self, name: str) -> dict:
        source = self.sources[name]
        lock = self._source_locks[name]
        async with lock:
            previous = {quote_key(quote) for quote in self.index.all_quotes() if quote.source == name}
            seen: set[tuple[str, ...]] = set()
            received = 0
            try:
                async for batch in self._batches(source):
                    seen.update(quote_key(quote) for quote in batch.quotes)
                    received += len(batch.quotes)
                    await self.apply_batch(batch)
                if getattr(source, "snapshot_mode", "complete") == "complete":
                    self.repository.prune_source(name, seen)
                    affected = self.index.remove_keys(previous - seen)
                    self._recalculate_many(affected)
                count = self.repository.record_source_success(name)
                return {"source": name, "status": "ok", "quote_count": count, "received": received, "error": None}
            except Exception as error:
                # A failed refresh never deletes the last valid boards.
                message = f"{type(error).__name__}: {error}"
                self.repository.record_source_error(name, message)
                return {"source": name, "status": "error", "quote_count": received, "error": message}

    async def refresh(self, source_name: str | None = None) -> list[dict]:
        if source_name is not None and source_name not in self.sources:
            raise KeyError(source_name)
        names = [source_name] if source_name else list(self.sources)
        # Independent providers refresh concurrently; ingestion is locked only per batch.
        return list(await asyncio.gather(*(self._refresh_one(name) for name in names)))

    async def ingest_snapshot(self, source: str, quotes: list[Quote]) -> dict:
        async with self._external_locks[source]:
            previous = {quote_key(quote) for quote in self.index.all_quotes() if quote.source == source}
            seen = {quote_key(quote) for quote in quotes}
            boards: dict[Board, list[Quote]] = defaultdict(list)
            for quote in quotes:
                boards[board_of(quote)].append(quote)
            results = []
            for board_quotes in boards.values():
                results.append(await self.apply_batch(QuoteBatch(tuple(board_quotes), replace_boards=True)))
            self.repository.prune_source(source, seen)
            affected = self.index.remove_keys(previous - seen)
            self._recalculate_many(affected)
            count = self.repository.record_source_success(source)
            return {
                "source": source, "status": "ok", "quote_count": count,
                "batches": len(results),
                "max_processing_ms": max((item["processing_ms"] for item in results), default=0),
            }

    async def ingest_incremental(self, quotes: list[Quote], replace_boards: bool = False) -> dict:
        return await self.apply_batch(QuoteBatch(tuple(quotes), replace_boards=replace_boards))

    async def run_stream(self, source_name: str) -> None:
        source = self.sources[source_name]
        if not hasattr(source, "stream_batches"):
            raise ValueError(f"Source {source_name} has no stream")
        if getattr(source, "bootstrap_before_stream", False):
            await self._refresh_one(source_name)
        attempt = 0
        host = getattr(source, "host", source_name)
        while True:
            try:
                async with self._collection_semaphore, self._host_locks[host]:
                    self._stream_states[source_name] = {"state": "running", "last_batch_at": self._stream_states.get(source_name, {}).get("last_batch_at"), "error": None}
                    async for batch in source.stream_batches():
                        await self.apply_batch(batch)
                        self._stream_states[source_name]["last_batch_at"] = datetime.now(UTC).isoformat()
                        attempt = 0
                self._stream_states[source_name]["state"] = "reconnecting"
                attempt += 1
            except asyncio.CancelledError:
                self._stream_states[source_name]["state"] = "stopped"
                raise
            except RetryAfterError as error:
                attempt = 0
                self._stream_states[source_name] = {
                    "state": "rate_limited", "last_batch_at": self._stream_states.get(source_name, {}).get("last_batch_at"),
                    "error": str(error),
                }
                await asyncio.sleep(error.retry_after)
                continue
            except Exception as error:
                self._stream_states[source_name] = {
                    "state": "error", "last_batch_at": self._stream_states.get(source_name, {}).get("last_batch_at"),
                    "error": f"{type(error).__name__}: {error}",
                }
                attempt += 1
                self.repository.record_source_error(source_name, f"{type(error).__name__}: {error}")
            await asyncio.sleep(min(30, 2 ** min(attempt, 5)))

    def opportunities(
        self,
        *,
        bank: Decimal,
        min_roi: Decimal,
        max_age_seconds: int,
        include_stale: bool,
        sport: str | None = None,
        bookmaker: str | None = None,
        market: str | None = None,
    ) -> list[Opportunity]:
        now = datetime.now(UTC)
        max_age = timedelta(seconds=max_age_seconds)
        result: list[Opportunity] = []
        for cached in self._cache.values():
            stale = any(now - stake.quote.collected_at > max_age for stake in cached.stakes)
            if stale and not include_stale:
                continue
            if cached.roi_percent < min_roi:
                continue
            if sport and cached.sport.casefold() != sport.casefold():
                continue
            if market and cached.market != market:
                continue
            if bookmaker and not any(stake.quote.bookmaker.casefold() == bookmaker.casefold() for stake in cached.stakes):
                continue
            item = self.engine.rebank(cached, bank) if bank != cached.bank else cached
            result.append(replace(item, is_stale=stale))
        return sorted(result, key=lambda item: (item.roi_percent, item.found_at), reverse=True)

    def events(self) -> list[dict]:
        groups = self.index.all_events()
        return [
            {
                "event_key": group.key,
                "sport": group.sport,
                "league": group.league,
                "home_team": group.home_team,
                "away_team": group.away_team,
                "starts_at": group.starts_at.isoformat(),
                "quote_count": len(group.quotes),
                "bookmakers": sorted({quote.bookmaker for quote in group.quotes}),
                "markets": sorted({quote.market for quote in group.quotes}),
            }
            for group in sorted(groups, key=lambda item: item.starts_at)
        ]

    def latest_quotes(
        self,
        *,
        market: str | None = None,
        sport: str | None = None,
        bookmaker: str | None = None,
        limit: int = 100,
    ) -> list[Quote]:
        quotes = self.index.all_quotes()
        if market:
            quotes = [quote for quote in quotes if quote.market == market]
        if sport:
            quotes = [quote for quote in quotes if quote.sport.casefold() == sport.casefold()]
        if bookmaker:
            quotes = [quote for quote in quotes if quote.bookmaker.casefold() == bookmaker.casefold()]
        return sorted(quotes, key=lambda quote: quote.collected_at, reverse=True)[:limit]

    def sources_status(self) -> list[dict]:
        states = self.repository.source_states()
        quote_counts: dict[str, int] = {}
        for quote in self.index.all_quotes():
            quote_counts[quote.source] = quote_counts.get(quote.source, 0) + 1
        result = []
        for name, source in self.sources.items():
            worker = self._stream_states.get(name, {"state": "idle", "last_batch_at": None, "error": None})
            state = states.get(name, {"status": "never_run", "finished_at": None, "quote_count": 0, "error": None}).copy()
            state["quote_count"] = quote_counts.get(name, 0)
            if worker.get("last_batch_at"):
                state["finished_at"] = worker["last_batch_at"]
                if worker.get("state") == "running":
                    state["status"] = "ok"
                    state["error"] = None
            result.append({
                "name": name,
                "kind": "demo" if source.is_demo else "live",
                "enabled": True,
                "streaming": getattr(source, "stream_autostart", False),
                "stream_supported": hasattr(source, "stream_batches"),
                "worker": worker,
                **state,
            })
        return result

    def health(self) -> dict:
        return {
            "status": "ok",
            "time": datetime.now(UTC).isoformat(),
            "quote_count": self.index.quote_count,
            "event_count": len(self.index.states),
            "live_sources_enabled": any(quote.source != "demo" for quote in self.index.all_quotes()),
            "live_sources_configured": any(not source.is_demo for source in self.sources.values()),
            "demo_enabled": "demo" in self.sources,
            "opportunity_count": len(self._cache),
            "stream_version": self.broker.version,
            "realtime": self.metrics,
            "collection": {
                "enabled": self.collection_enabled,
                "max_parallel": self.max_collection_parallel,
                "active_workers": sum(1 for state in self._stream_states.values() if state["state"] == "running"),
            },
        }

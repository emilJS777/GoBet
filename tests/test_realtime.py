import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.models import Board, QuoteBatch
from app.repository import QuoteRepository
from app.service import ScannerService
from app.sources.demo import DemoSource
from test_arbitrage import quote as make_quote


def quote(*args, **kwargs):
    kwargs["collected_at"] = datetime.now(UTC)
    return make_quote(*args, **kwargs)


def service_for(tmp_path):
    return ScannerService(QuoteRepository(str(tmp_path / "realtime.db")), [])


def test_incremental_batches_update_and_remove_only_affected_market(tmp_path):
    async def run():
        service = service_for(tmp_path)
        home = quote("A", "home", "2.10", source="feed")
        away = quote("B", "away", "2.10", source="feed")
        first = await service.ingest_incremental([home])
        assert first["affected_markets"] == 1
        assert len(service._cache) == 0
        second = await service.ingest_incremental([away])
        assert second["affected_markets"] == 1
        assert len(service._cache) == 1
        assert service.metrics["market_scans"] == 2

        changed = QuoteBatch((quote("A", "home", "1.80", source="feed"),), replace_boards=False)
        await service.apply_batch(changed)
        assert len(service._cache) == 0
        assert service.health()["quote_count"] == 2
        assert service.metrics["market_scans"] == 3

    asyncio.run(run())


def test_full_board_removal_deletes_suspended_quote_and_opportunity(tmp_path):
    async def run():
        service = service_for(tmp_path)
        over = quote("A", "over", "2.10", market="totals", line="2.5", source="feed")
        under = quote("B", "under", "2.10", market="totals", line="2.5", source="feed")
        await service.ingest_incremental([over, under])
        assert len(service._cache) == 1
        await service.apply_batch(QuoteBatch((), replace_boards=True, clear_boards=(Board("feed", "A", over.source_event_id),)))
        assert len(service._cache) == 0
        assert service.health()["quote_count"] == 1
        assert service.repository.quote_count() == 1

    asyncio.run(run())


def test_realtime_cache_matches_full_engine_after_scenario_update(tmp_path):
    async def run():
        service = service_for(tmp_path)
        quotes = [
            quote("A", "over", "2.10", market="totals", line="2.25", source="feed"),
            quote("B", "under", "2.10", market="totals", line="2.25", source="feed"),
        ]
        await service.ingest_incremental(quotes)
        cached = service.opportunities(
            bank=Decimal("1000"), min_roi=Decimal(0), max_age_seconds=300,
            include_stale=False,
        )
        full = service.engine.find(service.index.all_quotes(), include_stale=False)
        assert len(cached) == len(full) == 1
        assert cached[0].roi_percent == full[0].roi_percent
        assert cached[0].minimum_return == full[0].minimum_return

    asyncio.run(run())


def test_demo_refresh_uses_incremental_batches_and_keeps_results(tmp_path):
    async def run():
        repository = QuoteRepository(str(tmp_path / "demo.db"))
        service = ScannerService(repository, [DemoSource()])
        result = await service.refresh("demo")
        assert result[0]["status"] == "ok"
        assert repository.quote_count() == 21
        assert len(service._cache) == 3
        assert service.metrics["batches_processed"] >= 4

    asyncio.run(run())


def test_out_of_order_incremental_quote_cannot_override_newer_price(tmp_path):
    async def run():
        service = service_for(tmp_path)
        await service.ingest_incremental([
            quote("A", "home", "2.10", source="feed"),
            quote("B", "away", "2.10", source="feed"),
        ])
        old = make_quote("A", "home", "1.80", source="feed", collected_at=datetime.now(UTC) - timedelta(minutes=1))
        await service.ingest_incremental([old])
        current = next(quote for quote in service.index.all_quotes() if quote.bookmaker == "A")
        assert current.odds == Decimal("2.10")
        opportunities = service.opportunities(
            bank=Decimal("1000"), min_roi=Decimal(0), max_age_seconds=300, include_stale=False,
        )
        assert len(opportunities) == 1
        assert opportunities[0].roi_percent == Decimal("5.00")

    asyncio.run(run())


def test_delta_refresh_does_not_prune_unchanged_events(tmp_path):
    class DeltaSource:
        name = "delta"
        is_demo = False
        snapshot_mode = "delta"

        def __init__(self):
            self.calls = 0

        async def fetch_batches(self):
            self.calls += 1
            if self.calls == 1:
                yield QuoteBatch((
                    quote("A", "home", "2.10", source="delta"),
                    quote("B", "away", "2.10", source="delta"),
                ), replace_boards=True)

    async def run():
        repository = QuoteRepository(str(tmp_path / "delta.db"))
        source = DeltaSource()
        service = ScannerService(repository, [source])
        await service.refresh("delta")
        assert repository.quote_count() == 2
        await service.refresh("delta")
        assert repository.quote_count() == 2
        assert service.index.quote_count == 2

    asyncio.run(run())

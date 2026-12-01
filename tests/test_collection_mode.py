import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest

from app.config import Settings
from app.main import create_app
from app.repository import QuoteRepository
from app.service import ScannerService
from app.sources.demo import DemoSource
from app.sources.concurrency import as_completed_bounded
from app.sources.generic_json import GenericCollectorConfig, GenericJsonSource, load_generic_sources


def collector_dict(name="generic-book"):
    return {
        "name": name,
        "bookmaker": "Generic Book",
        "url": "https://book.example.com/api/events",
        "headers": {"X-API-KEY": "${GENERIC_TEST_KEY}"},
        "permission_confirmed": True,
        "respect_robots": True,
        "mapping": {
            "events": "events", "event_id": "id", "home": "home", "away": "away",
            "start": "startTime", "sport": "sport", "league": "league", "markets": "markets",
            "market_name": "_key", "outcomes": "selections", "outcome_name": "name", "odds": "price", "line": "line",
            "market_map": {"moneyline": "moneyline_3way", "totals": "totals"},
            "outcome_map": {"1": "home", "X": "draw", "2": "away", "Over": "over", "Under": "under"},
        },
    }


def payload():
    return {"events": [{
        "id": "evt-1", "home": "Arsenal", "away": "Chelsea", "sport": "soccer", "league": "EPL",
        "startTime": "2027-01-01T18:00:00Z",
        "markets": {
            "moneyline": {"selections": [{"name": "1", "price": 2.1}, {"name": "X", "price": 3.4}, {"name": "2", "price": 4.0}]},
            "totals": {"line": 2.5, "selections": [{"name": "Over", "price": 2.0}, {"name": "Under", "price": 1.9}]},
        },
    }]}


def test_generic_json_collector_mapping_raw_and_robots(monkeypatch, tmp_path):
    monkeypatch.setenv("GENERIC_TEST_KEY", "generic-secret")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        seen["key"] = request.headers.get("x-api-key")
        return httpx.Response(200, json=payload())

    repository = QuoteRepository(str(tmp_path / "generic.db"))
    source = GenericJsonSource(
        GenericCollectorConfig.from_dict(collector_dict()),
        transport=httpx.MockTransport(handler), raw_repository=repository,
    )

    async def run():
        return [batch async for batch in source.fetch_batches()]

    batches = asyncio.run(run())
    assert len(batches) == 1
    assert len(batches[0].quotes) == 5
    assert seen["key"] == "generic-secret"
    assert repository.raw_snapshot_status()[0]["endpoint"] == "https://book.example.com/api/events"


def test_generic_collector_stops_on_robots_disallow(monkeypatch):
    monkeypatch.setenv("GENERIC_TEST_KEY", "secret")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /api/")
        return httpx.Response(200, json=payload())

    source = GenericJsonSource(GenericCollectorConfig.from_dict(collector_dict()), transport=httpx.MockTransport(handler))

    async def run():
        return [batch async for batch in source.fetch_batches()]

    with pytest.raises(RuntimeError, match="disallows"):
        asyncio.run(run())


def test_thirty_generic_collectors_load_from_json():
    configs = []
    for index in range(30):
        item = collector_dict(f"book-{index}")
        item["respect_robots"] = False
        item["headers"] = {}
        configs.append(item)
    sources = load_generic_sources(Settings(direct_collectors_json=json.dumps(configs)))
    assert len(sources) == 30
    assert len({source.name for source in sources}) == 30


def test_bounded_tasks_finish_ready_first_and_never_exceed_limit():
    active = 0
    maximum = 0

    def task(name, delay):
        async def run():
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(delay)
            active -= 1
            return name
        return run

    async def run():
        factories = [task("fast", 0.01), task("slow-1", 0.04), task("slow-2", 0.03), task("slow-3", 0.02)]
        return [result async for result in as_completed_bounded(factories, 2)]

    results = asyncio.run(run())
    assert results[0] == "fast"
    assert maximum <= 2


def test_master_switch_controls_cloudbet_autostart(tmp_path):
    enabled = create_app(Settings(
        database_path=str(tmp_path / "enabled.db"), demo_autoload=False,
        cloudbet_api_key="test", autonomous_collection_enabled=True, collection_max_parallel=2,
    ))
    assert enabled.state.service.sources["cloudbet"].stream_autostart is True
    assert enabled.state.service.health()["collection"]["max_parallel"] == 2
    disabled = create_app(Settings(
        database_path=str(tmp_path / "disabled.db"), demo_autoload=False,
        cloudbet_api_key="test", autonomous_collection_enabled=False,
    ))
    assert disabled.state.service.sources["cloudbet"].stream_autostart is False


def test_streaming_source_status_uses_actual_quotes_and_current_worker(tmp_path):
    repository = QuoteRepository(str(tmp_path / "status.db"))
    service = ScannerService(repository, [DemoSource()])
    asyncio.run(service.refresh("demo"))
    repository.record_source_error("demo", "previous stream error")
    service._stream_states["demo"] = {
        "state": "running", "last_batch_at": "2026-12-01T15:16:54+00:00", "error": None,
    }
    status = service.sources_status()[0]
    assert status["status"] == "ok"
    assert status["quote_count"] == len(service.index.all_quotes()) > 0
    assert status["finished_at"] == "2026-12-01T15:16:54+00:00"
    assert status["error"] is None

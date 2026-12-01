import asyncio
import copy
from decimal import Decimal

import httpx
import pytest

from app.config import Settings
from app.main import create_app
from app.repository import QuoteRepository
from app.sources.cloudbet import CloudbetSource
from test_arbitrage import quote

EVENT = {
    "sequence": "97",
    "id": 6473660,
    "home": {"name": "Miami Heat"},
    "away": {"name": "Los Angeles Lakers"},
    "startTime": "2027-01-01T18:00:00Z",
    "status": "TRADING",
    "markets": {
        "basketball.moneyline": {"submarkets": {"period=ot&period=ft": {"selections": [
            {"outcome": "home", "params": "", "price": 1.264, "status": "SELECTION_ENABLED", "side": "BACK"},
            {"outcome": "away", "params": "", "price": 4.001, "status": "SELECTION_ENABLED", "side": "BACK"},
        ]}}},
        "basketball.handicap": {"submarkets": {"period=ot&period=ft": {"selections": [
            {"outcome": "home", "params": "handicap=-8", "price": 1.915, "status": "SELECTION_ENABLED", "side": "BACK"},
            {"outcome": "away", "params": "handicap=-8", "price": 1.95, "status": "SELECTION_ENABLED", "side": "BACK"},
        ]}}},
        "basketball.totals": {"submarkets": {"period=ot&period=ft": {"selections": [
            {"outcome": "over", "params": "total=204.5", "price": 1.924, "status": "SELECTION_ENABLED", "side": "BACK"},
            {"outcome": "under", "params": "total=204.5", "price": 1.942, "status": "SELECTION_ENABLED", "side": "BACK"},
            {"outcome": "over", "params": "total=204.5", "price": 2.5, "status": "SELECTION_DISABLED", "side": "BACK"},
        ]}}},
        "basketball.double_chance": {"submarkets": {"period=ot&period=ft": {"selections": [
            {"outcome": "home_draw", "params": "", "price": 2.1, "status": "SELECTION_ENABLED", "side": "BACK"},
            {"outcome": "home_away", "params": "", "price": 2.2, "status": "SELECTION_ENABLED", "side": "BACK"},
            {"outcome": "draw_away", "params": "", "price": 2.3, "status": "SELECTION_ENABLED", "side": "BACK"},
        ]}}},
    },
}
COMPETITION = {"name": "NBA", "key": "basketball-usa-nba", "sport": {"key": "basketball"}}


def test_cloudbet_event_parser_uses_official_schema():
    source = CloudbetSource(Settings(cloudbet_api_key="test"))
    from datetime import UTC, datetime
    quotes = source.parse_event(EVENT, COMPETITION, datetime.now(UTC))
    assert len(quotes) == 9
    assert all(quote.bookmaker == "Cloudbet" for quote in quotes)
    assert all(quote.source == "cloudbet" for quote in quotes)
    assert all(quote.url == "https://www.cloudbet.com/en/sports/basketball/usa-nba/6473660" for quote in quotes)
    handicap = next(quote for quote in quotes if quote.market == "asian_handicap")
    assert handicap.line == Decimal("-8")
    total = next(quote for quote in quotes if quote.market == "totals")
    assert total.line == Decimal("204.5")
    double = [quote for quote in quotes if quote.market == "double_chance"]
    assert {quote.outcome for quote in double} == {"home_draw", "home_away", "draw_away"}


def test_cloudbet_batch_flow_and_sequence_skip():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url.path))
        if request.url.path == "/pub/v2/odds/sports":
            return httpx.Response(200, json={"sports": [{"key": "basketball", "eventCount": 1}]})
        if request.url.path == "/pub/v2/odds/sports/basketball":
            return httpx.Response(200, json={"categories": [{"competitions": [{"name": "NBA", "key": "basketball-usa-nba", "eventCount": 1}]}]})
        if request.url.path == "/pub/v2/odds/competitions/basketball-usa-nba":
            return httpx.Response(200, json={"events": [EVENT]})
        return httpx.Response(404)

    source = CloudbetSource(
        Settings(cloudbet_api_key="secret", cloudbet_sports=("basketball",), cloudbet_max_competitions=1),
        transport=httpx.MockTransport(handler),
    )

    async def run():
        first = [batch async for batch in source.fetch_batches()]
        second = [batch async for batch in source.fetch_batches()]
        return first, second

    first, second = asyncio.run(run())
    assert len(first) == 1
    assert len(first[0].quotes) == 9
    assert second == []
    assert calls[-1].endswith("basketball-usa-nba")


def test_cloudbet_error_does_not_leak_key():
    source = CloudbetSource(Settings(cloudbet_api_key="cloud-secret"), transport=httpx.MockTransport(lambda request: httpx.Response(401)))

    async def run():
        async with httpx.AsyncClient(transport=source.transport) as client:
            with pytest.raises(RuntimeError) as captured:
                await source._get(client, "/sports")
            assert "HTTP 401" in str(captured.value)
            assert "cloud-secret" not in str(captured.value)

    asyncio.run(run())


def test_demo_disable_purges_existing_demo_quotes(tmp_path):
    path = str(tmp_path / "purge.db")
    repository = QuoteRepository(path)
    repository.replace_source_quotes("demo", [quote("DemoBook", "home", "2.1", source="demo")])
    create_app(Settings(database_path=path, demo_autoload=False))
    assert repository.quote_count() == 0


def test_cloudbet_removed_event_clears_active_board():
    include_event = True

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/pub/v2/odds/sports":
            return httpx.Response(200, json={"sports": [{"key": "basketball", "eventCount": 1}]})
        if request.url.path == "/pub/v2/odds/sports/basketball":
            return httpx.Response(200, json={"categories": [{"competitions": [{"name": "NBA", "key": "basketball-usa-nba", "eventCount": 1}]}]})
        if request.url.path == "/pub/v2/odds/competitions/basketball-usa-nba":
            return httpx.Response(200, json={"events": [EVENT] if include_event else []})
        return httpx.Response(404)

    source = CloudbetSource(
        Settings(cloudbet_api_key="secret", cloudbet_sports=("basketball",), cloudbet_max_competitions=1),
        transport=httpx.MockTransport(handler),
    )

    async def run():
        first = [batch async for batch in source.fetch_batches()]
        nonlocal include_event
        include_event = False
        second = [batch async for batch in source.fetch_batches()]
        return first, second

    first, second = asyncio.run(run())
    assert len(first) == 1
    assert len(second) == 1
    assert second[0].clear_boards[0].source_event_id == str(EVENT["id"])


def test_raw_snapshot_is_persisted_without_exposing_payload_in_status(tmp_path):
    repository = QuoteRepository(str(tmp_path / "raw.db"))
    repository.save_raw_snapshot("cloudbet", "/sports", {"sports": [{"key": "soccer"}]})
    repository.save_raw_snapshot("cloudbet", "/sports", {"sports": [{"key": "basketball"}]})
    status = repository.raw_snapshot_status()
    assert len(status) == 1
    assert status[0]["source"] == "cloudbet"
    assert status[0]["payload_bytes"] > 0
    assert "payload" not in status[0]


def test_cloudbet_duplicate_submarkets_use_latest_sequence():
    event = copy.deepcopy(EVENT)
    original = event["markets"]["basketball.moneyline"]["submarkets"]["period=ot&period=ft"]
    original["sequence"] = "97"
    duplicate = copy.deepcopy(original)
    duplicate["sequence"] = "98"
    duplicate["selections"][0]["price"] = 1.30
    duplicate["selections"][1]["price"] = 3.90
    event["markets"]["basketball.moneyline"]["submarkets"]["period=ft"] = duplicate
    source = CloudbetSource(Settings(cloudbet_api_key="test"))
    from datetime import UTC, datetime
    quotes = source.parse_event(event, COMPETITION, datetime.now(UTC))
    moneyline = [quote for quote in quotes if quote.market == "moneyline_2way"]
    assert len(moneyline) == 2
    assert {quote.outcome: quote.odds for quote in moneyline} == {"home": Decimal("1.30"), "away": Decimal("3.90")}

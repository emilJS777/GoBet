import asyncio
from datetime import UTC, datetime

import httpx

from app.config import Settings
from app.sources.cloudbet_public import CloudbetPublicSource
from app.sources.roobet import RoobetSource
from test_cloudbet import EVENT

MARKET_DEFINITIONS = {
    "1": {"name": "1x2", "market_type": "Result", "variants": {}},
    "10": {"name": "Double chance", "market_type": "Result", "variants": {}},
    "18": {"name": "Total", "market_type": "Total", "variants": {}},
}


def test_cloudbet_public_flow_uses_v7_discovery_and_v6_markets():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/v7/competitions/" in request.url.path:
            return httpx.Response(200, json={"data": {"events": [{"id": EVENT["id"]}]}})
        if "/v6/sports/events/" in request.url.path:
            return httpx.Response(200, json=EVENT)
        return httpx.Response(404)

    source = CloudbetPublicSource(
        Settings(cloudbet_public_competitions=("soccer-test",), cloudbet_public_max_events=1),
        transport=httpx.MockTransport(handler),
    )

    async def run():
        return [batch async for batch in source.fetch_batches()], [batch async for batch in source.fetch_batches()]

    first, second = asyncio.run(run())
    assert len(first) == 1
    assert len(first[0].quotes) == 9
    assert second == []


def roobet_payload(version="1"):
    return {
        "version": version,
        "sports": {"1": {"name": "Soccer", "slug": "soccer"}},
        "categories": {"cat": {"name": "England"}},
        "tournaments": {"tour": {"name": "Premier League"}},
        "events": {
            "evt-1": {
                "desc": {
                    "scheduled": 1798836000,
                    "sport": "1",
                    "category": "cat",
                    "tournament": "tour",
                    "competitors": [{"name": "Arsenal"}, {"name": "Chelsea"}],
                },
                "markets": {
                    "1": {"": {"1": {"k": "2.1"}, "2": {"k": "3.4"}, "3": {"k": "4.0"}}},
                    "18": {"total=2.5": {"12": {"k": "2.0"}, "13": {"k": "1.9"}}},
                    "10": {"": {"9": {"k": "2.0"}, "10": {"k": "2.1"}, "11": {"k": "2.2"}}},
                },
            }
        },
    }


def test_roobet_compact_schema_and_version_handling():
    calls = {"prematch": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/markets/en"):
            return httpx.Response(200, json=MARKET_DEFINITIONS)
        calls["prematch"] += 1
        return httpx.Response(200, json=roobet_payload("1"))

    source = RoobetSource(Settings(roobet_max_events=1), transport=httpx.MockTransport(handler))

    async def run():
        return [batch async for batch in source.fetch_batches()], [batch async for batch in source.fetch_batches()]

    first, second = asyncio.run(run())
    assert len(first) == 1
    assert len(first[0].quotes) == 8
    assert second == []
    assert {quote.outcome for quote in first[0].quotes if quote.market == "double_chance"} == {"home_draw", "home_away", "draw_away"}


def test_roobet_empty_new_version_clears_old_board():
    calls = {"prematch": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/markets/en"):
            return httpx.Response(200, json=MARKET_DEFINITIONS)
        calls["prematch"] += 1
        if calls["prematch"] == 1:
            return httpx.Response(200, json=roobet_payload("1"))
        return httpx.Response(200, json={"version": "2", "events": {}, "sports": {}, "categories": {}, "tournaments": {}})

    source = RoobetSource(Settings(roobet_max_events=1), transport=httpx.MockTransport(handler))

    async def run():
        first = [batch async for batch in source.fetch_batches()]
        second = [batch async for batch in source.fetch_batches()]
        return first, second

    first, second = asyncio.run(run())
    assert len(first) == 1
    assert len(second) == 1
    assert second[0].clear_boards[0].source_event_id == "evt-1"

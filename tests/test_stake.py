import asyncio
from datetime import UTC, datetime

import httpx
import pytest

from app.config import Settings
from app.sources.stake import StakeSource

FIXTURE_INFO = {
    "id": "fixture-id",
    "slug": "arsenal-chelsea",
    "startTime": 1798836000000,
    "updatedAt": 1798830000000,
    "competitors": ["Arsenal", "Chelsea"],
    "enabled": True,
}
PAYLOAD = {"fixture": {"groups": [{"markets": [
    {"name": "Match Winner - threeway", "status": "active", "outcomes": [
        {"name": "Arsenal", "odds": 2.1, "active": True},
        {"name": "Draw", "odds": 3.4, "active": True},
        {"name": "Chelsea", "odds": 4.0, "active": True},
    ]},
    {"name": "Double Chance", "status": "active", "outcomes": [
        {"name": "Arsenal or Draw", "odds": 2.0, "active": True},
        {"name": "Arsenal or Chelsea", "odds": 2.1, "active": True},
        {"name": "Draw or Chelsea", "odds": 2.2, "active": True},
    ]},
    {"name": "Total Goals", "status": "active", "specifiers": "total=2.5", "outcomes": [
        {"name": "Over", "odds": 2.0, "active": True},
        {"name": "Under", "odds": 1.9, "active": True},
    ]},
    {"name": "Asian Handicap", "status": "active", "specifiers": "handicap=-0.75", "outcomes": [
        {"name": "Arsenal", "odds": 2.0, "active": True},
        {"name": "Chelsea", "odds": 1.9, "active": True},
    ]},
]}]}}


def test_stake_fixture_parser():
    source = StakeSource(Settings(stake_api_key="test"))
    quotes = source.parse_fixture(FIXTURE_INFO, PAYLOAD, "soccer", "EPL", datetime.now(UTC))
    assert len(quotes) == 10
    assert {quote.outcome for quote in quotes if quote.market == "double_chance"} == {"home_draw", "home_away", "draw_away"}
    assert next(quote for quote in quotes if quote.market == "totals").line is not None
    assert next(quote for quote in quotes if quote.market == "asian_handicap").line is not None


def test_stake_flow_and_updated_at_skip():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sports":
            return httpx.Response(200, json=[{"slug": "soccer", "enabled": True}])
        if request.url.path == "/sports/soccer/categories":
            return httpx.Response(200, json={"categories": [{"slug": "england", "enabled": True}]})
        if request.url.path == "/sports/soccer/england/tournaments":
            return httpx.Response(200, json={"tournaments": [{"slug": "epl", "name": "Premier League", "enabled": True}]})
        if request.url.path == "/sports/soccer/england/epl/fixtures":
            return httpx.Response(200, json={"fixtures": [FIXTURE_INFO]})
        if request.url.path == "/fixtures/arsenal-chelsea":
            return httpx.Response(200, json=PAYLOAD)
        return httpx.Response(404)

    source = StakeSource(Settings(stake_api_key="secret", stake_sports=("soccer",), stake_max_tournaments=1), transport=httpx.MockTransport(handler))

    async def run():
        return [batch async for batch in source.fetch_batches()], [batch async for batch in source.fetch_batches()]

    first, second = asyncio.run(run())
    assert len(first) == 1
    assert len(first[0].quotes) == 10
    assert second == []


def test_stake_error_does_not_leak_key():
    source = StakeSource(Settings(stake_api_key="stake-secret"), transport=httpx.MockTransport(lambda request: httpx.Response(401)))

    async def run():
        async with httpx.AsyncClient(transport=source.transport) as client:
            with pytest.raises(RuntimeError) as captured:
                await source._get(client, "/sports")
            assert "HTTP 401" in str(captured.value)
            assert "stake-secret" not in str(captured.value)

    asyncio.run(run())

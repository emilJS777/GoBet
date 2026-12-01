import asyncio

import httpx
import pytest

from app.config import Settings
from app.sources.odds_api import TheOddsApiSource


def test_the_odds_api_event_mapping():
    source = TheOddsApiSource(Settings(odds_api_key="test"))
    event = {
        "id": "event-1",
        "sport_key": "soccer_epl",
        "sport_title": "EPL",
        "commence_time": "2027-01-01T18:00:00Z",
        "home_team": "Arsenal",
        "away_team": "Chelsea",
        "bookmakers": [{
            "title": "Bookmaker",
            "last_update": "2027-01-01T17:00:00Z",
            "markets": [
                {
                    "key": "h2h",
                    "last_update": "2027-01-01T17:00:00Z",
                    "outcomes": [
                        {"name": "Arsenal", "price": 2.1},
                        {"name": "Draw", "price": 3.4},
                        {"name": "Chelsea", "price": 4.0},
                    ],
                },
                {
                    "key": "totals",
                    "last_update": "2027-01-01T17:00:00Z",
                    "outcomes": [
                        {"name": "Over", "price": 2.0, "point": 2.5},
                        {"name": "Under", "price": 1.9, "point": 2.5},
                    ],
                },
            ],
        }],
    }
    quotes = source._event_quotes("soccer_epl", event)
    assert len(quotes) == 5
    h2h = [quote for quote in quotes if quote.market == "moneyline_3way"]
    assert {quote.outcome for quote in h2h} == {"home", "draw", "away"}
    totals = [quote for quote in quotes if quote.market == "totals"]
    assert {quote.outcome for quote in totals} == {"over", "under"}
    assert all(str(quote.line) == "2.5" for quote in totals)


def test_provider_http_error_does_not_leak_api_key():
    source = TheOddsApiSource(Settings(odds_api_key="very-secret-key"))

    async def run_test():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(401))) as client:
            with pytest.raises(RuntimeError) as captured:
                await source._fetch_sport(client, "soccer_epl")
            message = str(captured.value)
            assert "HTTP 401" in message
            assert "very-secret-key" not in message
            assert "apiKey" not in message

    asyncio.run(run_test())

import asyncio
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.sources.odds_api_io import OddsApiIoSource, _chunks

EVENT = {
    "id": "event-1",
    "home": "Arsenal",
    "away": "Chelsea",
    "date": "2027-01-01T18:00:00Z",
    "sport": "football",
    "league": "Premier League",
}


def test_extended_market_mapping():
    source = OddsApiIoSource(Settings(odds_api_io_key="test"))
    markets = [
        {"name": "ML", "updatedAt": "2027-01-01T17:00:00Z", "odds": [{"home": "2.1", "draw": "3.4", "away": "4.0"}]},
        {"name": "Double Chance", "odds": [{"home": "1.4", "draw": "1.5", "away": "1.6"}]},
        {"name": "Draw No Bet", "odds": [{"home": "1.8", "away": "2.0"}]},
        {"name": "Spread", "odds": [{"hdp": -0.75, "home": "1.9", "away": "2.0"}]},
        {"name": "Spread", "basis": "rest_of_match", "odds": [{"hdp": 0, "home": "1.9", "away": "2.0"}]},
        {"name": "Totals", "odds": [{"hdp": 2.25, "over": "1.9", "under": "2.0"}]},
        {"name": "Totals HT", "odds": [{"hdp": 1.5, "over": "1.8", "under": "2.1"}]},
        {"name": "Team Total Home", "odds": [{"hdp": 1.5, "over": "1.8", "under": "2.0"}]},
        {"name": "Both Teams To Score", "odds": [{"yes": "1.8", "no": "2.0"}]},
        {"name": "First Team To Score", "odds": [{"home": "1.8", "away": "2.2", "none": "8.0"}]},
        {"name": "Odd/Even", "odds": [{"odd": "1.9", "even": "1.9"}]},
        {"name": "European Handicap", "odds": [{"hdp": -1, "home": "2.0", "draw": "3.5", "away": "3.0"}]},
        {"name": "Corners Race", "odds": [{"hdp": 7, "home": "2.0", "away": "2.8", "neither": "4.0"}]},
        {"name": "Half Time / Full Time", "odds": [{"label": "Home/Home", "home": "4.0"}, {"label": "X/2", "home": "8.0"}]},
        {"name": "Correct Score", "odds": [{"label": "1:0", "home": "7.0"}]},
    ]
    quotes = source.parse_board(EVENT, "Vbet", markets)
    by_market = {}
    for quote in quotes:
        by_market.setdefault((quote.market, quote.period), []).append(quote)
    assert {quote.outcome for quote in by_market[("double_chance", "full_time")]} == {"home_draw", "home_away", "draw_away"}
    assert len(by_market[("draw_no_bet", "full_time")]) == 2
    assert len(by_market[("asian_handicap", "full_time")]) == 2
    assert len(by_market[("asian_handicap_rest_of_match", "full_time")]) == 2
    assert by_market[("totals", "full_time")][0].line == Decimal("2.25")
    assert len(by_market[("totals", "first_half")]) == 2
    assert len(by_market[("team_total_home", "full_time")]) == 2
    assert len(by_market[("first_team_to_score", "full_time")]) == 3
    assert len(by_market[("corners_race", "full_time")]) == 3
    assert {quote.outcome for quote in by_market[("ht_ft", "full_time")]} == {"home_home", "draw_away"}
    assert not any(quote.market == "correct_score" for quote in quotes)


def test_provider_error_never_exposes_api_key():
    source = OddsApiIoSource(Settings(odds_api_io_key="io-secret"))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(401))) as client:
            with pytest.raises(RuntimeError) as captured:
                await source._get(client, "/odds", {"eventId": "1"})
            assert "HTTP 401" in str(captured.value)
            assert "io-secret" not in str(captured.value)
            assert "apiKey" not in str(captured.value)

    asyncio.run(run())


def test_snapshot_chunks_cover_dozens_of_bookmakers():
    bookmakers = [f"Book {index}" for index in range(65)]
    chunks = list(_chunks(bookmakers, 30))
    assert [len(chunk) for chunk in chunks] == [30, 30, 5]
    assert sum(chunks, []) == bookmakers


def test_stream_update_and_delete_messages(monkeypatch):
    source = OddsApiIoSource(Settings(odds_api_io_key="test"))
    source.events["event-1"] = EVENT
    messages = [
        {"type": "welcome"},
        {"type": "updated", "seq": 10, "id": "event-1", "bookie": "Vbet", "markets": [{"name": "ML", "odds": [{"home": "2.1", "draw": "3.4", "away": "4.0"}]}]},
        {"type": "no_markets", "seq": 11, "id": "event-1", "bookie": "Vbet", "markets": []},
    ]

    class FakeWebSocket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def __aiter__(self):
            self.iterator = iter(messages)
            return self

        async def __anext__(self):
            import json
            try:
                return json.dumps(next(self.iterator))
            except StopIteration:
                raise StopAsyncIteration

    monkeypatch.setattr("app.sources.odds_api_io.websockets.connect", lambda *args, **kwargs: FakeWebSocket())

    async def run():
        return [batch async for batch in source.stream_batches()]

    batches = asyncio.run(run())
    assert len(batches) == 2
    assert len(batches[0].quotes) == 3
    assert batches[1].clear_boards[0].bookmaker == "Vbet"
    assert source.last_seq == 11


def test_bookmaker_catalog_marks_armenia_only_from_verified_configuration(tmp_path):
    class StaticCatalog:
        async def items(self):
            return [
                {"name": "Vbet", "active": True, "status": "ok", "reason": None, "provider": "odds-api-io"},
                {"name": "Other", "active": True, "status": "degraded", "reason": "maintenance", "provider": "odds-api-io"},
            ]

    settings = Settings(database_path=str(tmp_path / "catalog.db"), demo_autoload=False, armenia_bookmakers=("Vbet",))
    with TestClient(create_app(settings, catalog=StaticCatalog())) as client:
        response = client.get("/api/v1/bookmakers/catalog")
        assert response.status_code == 200
        assert response.json()["total"] == 2
        assert response.json()["items"][0]["armenia_availability"] == "verified_by_configuration"
        armenia = client.get("/api/v1/bookmakers/catalog", params={"armenia_only": True}).json()
        assert armenia["total"] == 1
        assert armenia["items"][0]["name"] == "Vbet"

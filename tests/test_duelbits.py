import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import httpx

from app.config import Settings
from app.sources.duelbits import DuelbitsSource, parse_duelbits_event

NOW = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)


def event_fixture():
    return {
        "id": "sr:match:72221444",
        "state": "upcoming",
        "status": "not_started",
        "startTime": "2026-12-01T20:00:00.000Z",
        "marketCount": 280,
        "tournament": {"name": "Premier League"},
        "competitors": [
            {"qualifier": "home", "name": "Coventry City"},
            {"qualifier": "away", "name": "Ipswich Town"},
        ],
    }


def group(market_id, name, outcomes):
    return {
        "marketId": market_id,
        "name": name,
        "groups": ["all", "regular_play"],
        "markets": [{"status": "active", "outcomes": outcomes}],
    }


def outcome(ext_id, name, odds):
    return {"extId": str(ext_id), "name": name, "odds": odds, "active": True}


def groups_fixture():
    return [
        group("1", "1x2", [outcome(1, "Coventry", 2.47), outcome(2, "draw", 3.5), outcome(3, "Ipswich", 2.85)]),
        group("10", "Double chance", [outcome(9, "Coventry or draw", 1.43), outcome(10, "Coventry or Ipswich", 1.33), outcome(11, "draw or Ipswich", 1.55)]),
        group("11", "Draw no bet", [outcome(4, "Coventry", 1.76), outcome(5, "Ipswich", 2.04)]),
        group("16", "Handicap", [outcome(1714, "Coventry (+0.75)", 1.31), outcome(1715, "Ipswich (-0.75)", 3.38)]),
        group("18", "Total", [outcome(12, "over 3.25", 2.47), outcome(13, "under 3.25", 1.55)]),
        group("26", "Odd/even", [outcome(70, "odd", 2.01), outcome(72, "even", 1.85)]),
        group("29", "Both teams to score", [outcome(74, "yes", 1.6), outcome(76, "no", 2.35)]),
    ]


def test_duelbits_parser_uses_market_names_outcomes_and_signed_lines():
    quotes = parse_duelbits_event(event_fixture(), groups_fixture(), NOW)
    assert len(quotes) == 16
    assert {(q.market, q.outcome): q.odds for q in quotes}[("btts", "yes")] == Decimal("1.6")
    assert {(q.market, q.outcome): q.odds for q in quotes}[("odd_even", "odd")] == Decimal("2.01")
    assert next(q for q in quotes if q.market == "totals").line == Decimal("3.25")
    assert next(q for q in quotes if q.market == "asian_handicap").line == Decimal("0.75")
    assert all(q.url == "https://duelbits.com/en/sportsbook/soccer/match/72221444-Coventry-City-vs-Ipswich-Town" for q in quotes)


def test_duelbits_rejects_changed_market_meaning_and_incomplete_outcomes():
    groups = groups_fixture()
    groups[-1]["name"] = "Odd/even"
    groups[0]["markets"][0]["outcomes"] = groups[0]["markets"][0]["outcomes"][:2]
    quotes = parse_duelbits_event(event_fixture(), groups, NOW)
    assert "btts" not in {q.market for q in quotes}
    assert "moneyline_3way" not in {q.market for q in quotes}


def test_duelbits_fetch_uses_public_endpoints_and_full_board_batches():
    event = event_fixture()
    groups = groups_fixture()
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path.endswith("/homepage/events"):
            return httpx.Response(200, json={"data": [{"tournaments": [{"events": [{"id": "sr:match:empty", "state": "upcoming", "status": "not_started", "marketCount": 1}, event]}]}]})
        assert request.url.path.endswith("/tabs/markets")
        assert request.url.params["marketIds"] == "1,10,11,16,18,26,29"
        return httpx.Response(200, json=groups)

    class Raw:
        def __init__(self): self.endpoints = []
        def save_raw_snapshot(self, source, endpoint, payload): self.endpoints.append(endpoint)

    async def run():
        raw = Raw()
        source = DuelbitsSource(Settings(duelbits_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 16
        assert batches[0].replace_boards is True
        assert raw.endpoints == ["homepage:soccer", "event:sr:match:72221444:markets"]

    asyncio.run(run())
    assert calls[0] == "https://duelbits.com/robots.txt"
    assert any("/homepage/events" in url for url in calls)

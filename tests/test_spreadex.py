import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import httpx

from app.config import Settings
from app.sources.spreadex import SpreadexSource, parse_spreadex_event

NOW = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)


def panel_item():
    return {
        "menuId": "8721134",
        "name": "Chelsea v Crystal Palace",
        "pricingPageId": 11170365,
        "fixedOddsStatus": 1,
        "inPlayStatus": "S",
        "isHidden": False,
        "isGreyed": False,
        "eventStartTimeMs": 1798836000000,
        "teamKit": {"team1Name": "Chelsea", "team2Name": "Crystal Palace"},
    }


def selection(menu_id, team, numerator, denominator):
    return {
        "menuId": menu_id,
        "selection": {
            "team": team,
            "numerator": numerator,
            "denominator": denominator,
            "status": 210002,
            "viewableOnline": 1,
            "isLinebet": False,
            "market": {"marketName": "Match Result", "allowSpBets": False, "onlySpBets": False},
        },
    }


def selections():
    return [
        selection("8721134", "Chelsea", 8, 13),
        selection("8721134", None, 17, 5),
        selection("8721134", "Crystal Palace", 4, 1),
    ]


def test_spreadex_fixed_fraction_prices_and_event_url():
    quotes = parse_spreadex_event(panel_item(), [item["selection"] for item in selections()], "Premier League", NOW)
    assert len(quotes) == 3
    assert {q.outcome for q in quotes} == {"home", "draw", "away"}
    prices = {q.outcome: q.odds for q in quotes}
    assert prices["home"] == Decimal(1) + Decimal(8) / Decimal(13)
    assert prices["draw"] == Decimal(1) + Decimal(17) / Decimal(5)
    assert prices["away"] == Decimal(5)
    assert all(q.url == "https://www.spreadex.com/sports/en-GB/spread-betting/football/premier-league/chelsea-v-crystal-palace/fo/p11170365" for q in quotes)


def test_spreadex_rejects_spread_market_and_incomplete_board():
    changed = selections()
    changed[0]["selection"]["market"]["allowSpBets"] = True
    assert parse_spreadex_event(panel_item(), [item["selection"] for item in changed], "Premier League", NOW) == []
    assert parse_spreadex_event(panel_item(), [item["selection"] for item in selections()[:2]], "Premier League", NOW) == []


def test_spreadex_fetch_uses_public_model_and_full_board_batches():
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        reference = request.url.params["modelRef"]
        if reference.endswith("panel:10047"):
            return httpx.Response(200, json={"model": {"name": "Premier League", "panelItems": [panel_item()]}})
        return httpx.Response(200, json={"model": {"couponItems": selections()}})

    class Raw:
        def __init__(self): self.endpoints = []
        def save_raw_snapshot(self, source, endpoint, payload): self.endpoints.append(endpoint)

    async def run():
        raw = Raw()
        source = SpreadexSource(Settings(spreadex_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3
        assert batches[0].replace_boards is True
        assert raw.endpoints == ["panel:premier-league", "panel-items:match-result"]

    asyncio.run(run())
    assert calls[0] == "https://www.spreadex.com/robots.txt"
    assert sum("SubscribeModel" in url for url in calls) == 2


def test_spreadex_registers_as_independent_source(tmp_path):
    from app.main import create_app
    app = create_app(Settings(
        database_path=str(tmp_path / "spreadex.db"), demo_autoload=False,
        autonomous_collection_enabled=True, collection_sources=("spreadex",), spreadex_enabled=True,
    ))
    assert set(app.state.service.sources) == {"spreadex"}
    assert app.state.service.sources["spreadex"].stream_autostart is True

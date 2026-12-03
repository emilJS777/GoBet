import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from app.config import Settings
from app.sources.maxbet import MaxbetSource, parse_maxbet_event
from app.sources.polymarket import PolymarketSource, parse_polymarket_event
from app.sources.sxbet import SXBetSource, discover_sxbet_fixtures, parse_sxbet_fixture
from app.sources.winamax import WinamaxSource, _engine_packet, parse_winamax_event

NOW = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)
START = datetime(2027, 1, 1, 20, 15, tzinfo=UTC)
START_MS = int(START.timestamp() * 1000)


class Raw:
    def __init__(self):
        self.endpoints = []

    def save_raw_snapshot(self, source, endpoint, payload):
        self.endpoints.append(endpoint)


def polymarket_event():
    teams = [
        {"name": "Brentford FC", "alias": "Brentford", "ordering": "home"},
        {"name": "Arsenal FC", "alias": "Arsenal", "ordering": "away"},
    ]

    def market(identifier, title, ask):
        return {
            "id": identifier, "sportsMarketType": "moneyline", "line": None,
            "groupItemTitle": title, "outcomes": '["Yes", "No"]',
            "bestAsk": ask, "lastTradePrice": 0.01, "active": True, "closed": False,
            "acceptingOrders": True, "enableOrderBook": True,
        }

    return {
        "id": "1455055", "slug": "epl-bre-ars-2027-01-01", "parentEventId": None,
        "active": True, "closed": False, "startTime": START.isoformat().replace("+00:00", "Z"),
        "teams": teams, "sport": {"name": "Premier League"}, "tags": [{"slug": "soccer"}],
        "markets": [
            market("1", "Brentford FC", 0.25),
            market("2", "Draw (Brentford FC vs. Arsenal FC)", 0.27),
            market("3", "Arsenal FC", 0.49),
        ],
    }


def test_polymarket_uses_executable_yes_ask_and_exact_event_url():
    quotes = parse_polymarket_event(polymarket_event(), NOW)
    assert len(quotes) == 3
    prices = {quote.outcome: quote.odds for quote in quotes}
    assert prices["home"] == Decimal(4)
    assert prices["draw"] == Decimal(1) / Decimal("0.27")
    assert prices["away"] == Decimal(1) / Decimal("0.49")
    assert all(quote.odds != Decimal(100) for quote in quotes)  # lastTradePrice=0.01 is ignored.
    assert all(quote.url == "https://polymarket.com/event/epl-bre-ars-2027-01-01" for quote in quotes)


def test_polymarket_rejects_missing_ask_and_non_binary_market():
    event = polymarket_event()
    event["markets"][0]["bestAsk"] = None
    assert parse_polymarket_event(event, NOW) == []
    event = polymarket_event()
    event["markets"][0]["outcomes"] = '["Brentford FC", "Arsenal FC"]'
    assert parse_polymarket_event(event, NOW) == []


def test_polymarket_fetch_raw_snapshot_and_robots():
    def handler(request):
        if request.url.host == "polymarket.com":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        assert request.url.params["tag_slug"] == "soccer"
        return httpx.Response(200, json=[polymarket_event()])

    async def run():
        raw = Raw()
        source = PolymarketSource(Settings(polymarket_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3
        assert batches[0].replace_boards is True
        assert raw.endpoints == ["events:sports"]

    asyncio.run(run())


def sxbet_fixture():
    def market(kind, name, price):
        return {
            "marketType": kind, "betGroup": "1X2", "outcomeOneName": name,
            "outcomeTwoName": f"Not {name}", "bestOddsOutcomeOne": "74625000000000000000",
            "bestOddsOutcomeTwo": price, "tradingModes": ["CLOB"],
        }

    return {
        "id": "L20985472", "eventId": "L20985472", "sportId": 5, "status": 1,
        "leagueLabel": "English Premier League", "gameTime": START.isoformat().replace("+00:00", "Z"),
        "teamOne": "Liverpool", "teamTwo": "Sunderland",
        "markets": [
            market("TEAM_ONE_1X2", "Liverpool", "24000000000000000000"),
            market("TIE_1X2", "Tie", "83250000000000000000"),
            market("TEAM_TWO_1X2", "Sunderland", "90375000000000000000"),
        ],
    }


def sxbet_html(fixture):
    payload = {"props": {"pageProps": {"seo": {"seed": {
        "leagueSlug": "english-premier-league", "league": {"1X2": {"days": [{"fixtures": [fixture]}]}},
    }}}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script></html>'


def test_sxbet_real_schema_formula_and_event_url():
    slug, fixtures = discover_sxbet_fixtures(sxbet_html(sxbet_fixture()))
    assert slug == "english-premier-league" and fixtures == [sxbet_fixture()]
    quotes = parse_sxbet_fixture(fixtures[0], slug, NOW)
    prices = {quote.outcome: quote.odds for quote in quotes}
    assert prices["home"] == Decimal(100) / Decimal(76)
    assert prices["draw"] == Decimal(100) / Decimal("16.75")
    assert prices["away"] == Decimal(100) / Decimal("9.625")
    assert all(quote.url == "https://sx.bet/soccer/english-premier-league/event/L20985472/1X2" for quote in quotes)


def test_sxbet_does_not_fabricate_missing_executable_side():
    fixture = sxbet_fixture()
    fixture["markets"][0]["bestOddsOutcomeTwo"] = None
    assert parse_sxbet_fixture(fixture, "english-premier-league", NOW) == []


def test_sxbet_fetch_raw_snapshot():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, text=sxbet_html(sxbet_fixture()), headers={"content-type": "text/html"})

    async def run():
        raw = Raw()
        source = SXBetSource(Settings(sx_bet_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3
        assert raw.endpoints == ["league:english-premier-league:ssr"]

    asyncio.run(run())


def maxbet_event():
    return {
        "id": 24468720, "home": "Chelsea", "away": "Crystal Palace", "kickOffTime": START_MS,
        "status": 0, "blocked": False, "sport": "S", "leagueId": 152506,
        "leagueName": "ENGLAND Premier League", "odds": {"1": 1.64, "2": 4.3, "3": 5.1},
    }


def test_maxbet_decimal_1x2_mapping_and_event_url():
    quotes = parse_maxbet_event(maxbet_event(), NOW)
    assert {quote.outcome: quote.odds for quote in quotes} == {"home": Decimal("1.64"), "draw": Decimal("4.3"), "away": Decimal("5.1")}
    assert all(quote.url == "https://www.maxbet.rs/en/sport-betting/football/S/england-premier-league/152506/special/chelsea-v-crystal-palace/24468720" for quote in quotes)


def test_maxbet_rejects_incomplete_or_non_soccer_board():
    event = maxbet_event()
    del event["odds"]["2"]
    assert parse_maxbet_event(event, NOW) == []
    event = maxbet_event()
    event["sport"] = "B"
    assert parse_maxbet_event(event, NOW) == []


def test_maxbet_fetch_spa_robots_fallback_and_removed_board():
    responses = [[maxbet_event()], []]

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="<html>Angular application</html>", headers={"content-type": "text/html"})
        if request.url.path == "/restapi/offer/en/categories/top/gl":
            return httpx.Response(200, json={"categories": [{"children": [{"id": "152506", "type": "LEAGUE", "sport": "S", "count": 1}]}]})
        if request.url.path == "/restapi/offer/en/sport/S/league/152506/mob":
            return httpx.Response(200, json={"esMatches": responses.pop(0)})
        return httpx.Response(404)

    async def run():
        raw = Raw()
        source = MaxbetSource(Settings(maxbet_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        first = [batch async for batch in source.fetch_batches()]
        assert len(first) == 1 and len(first[0].quotes) == 3
        second = [batch async for batch in source.fetch_batches()]
        assert len(second) == 1 and second[0].quotes == ()
        assert second[0].clear_boards[0].source_event_id == "24468720"
        assert raw.endpoints == ["categories:top", "league:152506"] * 2

    asyncio.run(run())


def winamax_payload():
    return {
        "matches": {"72221448": {
            "matchId": 72221448, "sportId": 1, "status": "PREMATCH", "available": True,
            "mainBetId": 749574396, "matchStart": int(START.timestamp()), "tournamentId": 1,
            "competitor1Name": "Liverpool", "competitor2Name": "Sunderland",
        }},
        "bets": {"749574396": {
            "betId": 749574396, "matchId": 72221448, "marketId": 1, "template": "3way",
            "available": True, "betTypeIsLive": False, "specialBetValue": "type=prematch",
            "outcomes": [2273883165, 2273883166, 2273883167],
        }},
        "outcomes": {
            "2273883165": {"code": "1", "available": True},
            "2273883166": {"code": "x", "available": True},
            "2273883167": {"code": "2", "available": True},
        },
        "odds": {"2273883165": 1.2, "2273883166": 5.8, "2273883167": 10.0},
        "tournaments": {"1": {"tournamentName": "Premier League"}},
    }


def test_winamax_uof_main_bet_mapping_and_event_url():
    payload = winamax_payload()
    quotes = parse_winamax_event(payload["matches"]["72221448"], payload, NOW)
    assert {quote.outcome: quote.odds for quote in quotes} == {"home": Decimal("1.2"), "draw": Decimal("5.8"), "away": Decimal("10.0")}
    assert all(quote.url == "https://www.winamax.fr/paris-sportifs/match/72221448" for quote in quotes)


def test_winamax_rejects_wrong_market_or_unavailable_outcome():
    payload = winamax_payload()
    payload["bets"]["749574396"]["template"] = "12"
    assert parse_winamax_event(payload["matches"]["72221448"], payload, NOW) == []
    payload = winamax_payload()
    payload["outcomes"]["2273883165"]["available"] = False
    assert parse_winamax_event(payload["matches"]["72221448"], payload, NOW) == []


def test_winamax_engine_packet_uses_character_length():
    packet = '42["m",{"team":"Real Sociedad de Fútbol"}]'
    assert _engine_packet(f"{len(packet)}:{packet} trailing") == packet


def test_winamax_polling_fetch_and_raw_snapshot():
    calls = []
    message = '42' + json.dumps(["m", winamax_payload()], ensure_ascii=False)

    def packet(text):
        return f"{len(text)}:{text}"

    def handler(request):
        calls.append((request.method, str(request.url), request.content.decode()))
        if request.url.host == "www.winamax.fr":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if "sid" not in request.url.params:
            return httpx.Response(200, text=packet('0{"sid":"test-session"}'))
        if request.method == "POST":
            assert request.content.decode() == packet('42["m",{"route":"home"}]')
            return httpx.Response(200, text="ok")
        if not any(method == "POST" for method, _, _ in calls):
            return httpx.Response(200, text="2:40")
        return httpx.Response(200, text=packet(message))

    async def run():
        raw = Raw()
        source = WinamaxSource(Settings(winamax_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3
        assert raw.endpoints == ["uof:home:polling"]

    asyncio.run(run())


def test_all_four_register_with_bounded_workers(tmp_path):
    from app.main import create_app
    app = create_app(Settings(
        database_path=str(tmp_path / "additional.db"), demo_autoload=False,
        autonomous_collection_enabled=True, collection_max_parallel=4,
        polymarket_enabled=True, winamax_enabled=True, sx_bet_enabled=True, maxbet_enabled=True,
    ))
    assert set(app.state.service.sources) == {"polymarket", "winamax", "sx-bet", "maxbet"}
    assert all(source.stream_autostart for source in app.state.service.sources.values())
    assert app.state.service.health()["collection"]["max_parallel"] == 4

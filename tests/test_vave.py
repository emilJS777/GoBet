import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from app.config import Settings
from app.sources.vave import MARKETS, VaveSource, parse_platform_event, validate_market_definitions


NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
AUTHORITATIVE_MARKETS = [
    {"i": 621, "n": "1x2"}, {"i": 545, "n": "Double chance"},
    {"i": 289, "n": "Total"}, {"i": 1286, "n": "Asian total"},
    {"i": 1090, "n": "Asian Total"}, {"i": 557, "n": "Handicap"},
    {"i": 1091, "n": "Asian Handicap"}, {"i": 868, "n": "Draw no bet"},
    {"i": 503, "n": "Odd/even"}, {"i": 589, "n": "Both teams to score"},
]
AUTHORITATIVE_OUTCOMES = [
    {"i": 1, "n": "{$competitor1}"}, {"i": 2, "n": "draw"}, {"i": 3, "n": "{$competitor2}"},
    {"i": 4, "n": "{$competitor1}"}, {"i": 5, "n": "{$competitor2}"},
    {"i": 9, "n": "{$competitor1} or draw"}, {"i": 10, "n": "{$competitor1} or {$competitor2}"},
    {"i": 11, "n": "draw or {$competitor2}"}, {"i": 12, "n": "over {total}"},
    {"i": 13, "n": "under {total}"}, {"i": 70, "n": "odd"}, {"i": 72, "n": "even"},
    {"i": 74, "n": "yes"}, {"i": 76, "n": "no"},
    {"i": 1714, "n": "{$competitor1} ({+hcp})"}, {"i": 1715, "n": "{$competitor2} ({-hcp})"},
]


def fixture():
    event = {
        "id": 12468547,
        "competitor1Id": 292072,
        "competitor2Id": 288858,
        "leagueId": 1067901,
        "translationSlug": "coventry-city-ipswich-town",
        "defaultSlug": "coventry-city-ipswich-town",
        "time": "2026-12-01 20:00:00",
    }
    relations = {
        "competitors": [
            {"id": 292072, "name": "Coventry City"},
            {"id": 288858, "name": "Ipswich Town"},
        ],
        "league": [{"id": 1067901, "name": "England. Premier League", "translationSlug": "england-premier-league", "defaultSlug": "england-premier-league"}],
        "odds": {"12468547": [
            {"id": 621, "status": 1, "specifiers": None, "outcomes": [
                {"id": 1, "active": 1, "odds": 2.44},
                {"id": 2, "active": 1, "odds": 3.46},
                {"id": 3, "active": 1, "odds": 2.78},
            ]},
            {"id": 545, "status": 1, "specifiers": None, "outcomes": [
                {"id": 9, "active": 1, "odds": 1.42},
                {"id": 10, "active": 1, "odds": 1.3},
                {"id": 11, "active": 1, "odds": 1.54},
            ]},
            {"id": 1286, "status": 1, "specifiers": "total=2.75", "outcomes": [
                {"id": 12, "active": 1, "odds": 1.94},
                {"id": 13, "active": 1, "odds": 1.84},
            ]},
            {"id": 557, "status": 1, "specifiers": "hcp=-0.75", "outcomes": [
                {"id": 1714, "active": 1, "odds": 2.04},
                {"id": 1715, "active": 1, "odds": 1.75},
            ]},
            {"id": 503, "status": 1, "specifiers": None, "outcomes": [
                {"id": 70, "active": 1, "odds": 1.9},
                {"id": 72, "active": 1, "odds": 1.84},
            ]},
            {"id": 589, "status": 1, "specifiers": None, "outcomes": [
                {"id": 74, "active": 1, "odds": 1.54},
                {"id": 76, "active": 1, "odds": 2.38},
            ]},
            {"id": 467, "status": 1, "specifiers": None, "outcomes": [
                {"id": 3735, "active": 1, "odds": 4.2},
            ]},
        ]},
    }
    return event, relations


def test_vave_maps_only_complete_verified_markets():
    event, relations = fixture()
    quotes = parse_platform_event(event, relations, NOW)
    assert len(quotes) == 14
    assert {(q.market, q.outcome) for q in quotes} >= {
        ("moneyline_3way", "home"), ("moneyline_3way", "draw"), ("moneyline_3way", "away"),
        ("double_chance", "home_draw"), ("totals", "over"),
        ("asian_handicap", "away"), ("btts", "yes"), ("odd_even", "even"),
    }
    total = next(q for q in quotes if q.market == "totals")
    handicap = next(q for q in quotes if q.market == "asian_handicap" and q.outcome == "home")
    assert next(q for q in quotes if q.market == "btts" and q.outcome == "yes").odds == Decimal("1.54")
    assert next(q for q in quotes if q.market == "odd_even" and q.outcome == "odd").odds == Decimal("1.9")
    assert total.line == Decimal("2.75")
    assert handicap.line == Decimal("-0.75")
    assert all(q.sport == "football" and q.starts_at.isoformat() == "2026-12-01T20:00:00+00:00" for q in quotes)
    expected = "https://vave.com/en/prematch/football/1067901-england-premier-league/12468547-coventry-city-ipswich-town"
    assert all(q.url == expected for q in quotes)


def test_vave_skips_inactive_incomplete_and_malformed_lines():
    event, relations = fixture()
    markets = relations["odds"]["12468547"]
    markets[0]["outcomes"][1]["active"] = 0
    markets[2]["specifiers"] = "total=unknown"
    markets[3]["outcomes"] = markets[3]["outcomes"][:1]
    quotes = parse_platform_event(event, relations, NOW)
    assert {q.market for q in quotes} == {"double_chance", "btts", "odd_even"}
    assert len(quotes) == 7


def test_vave_fetch_uses_public_json_and_full_board_batches():
    event, relations = fixture()
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if request.url.host == "vave.com":
            return httpx.Response(200, text="User-agent: *\nAllow: *\nDisallow: /admin/\n")
        assert request.url.host == "platform.vave.com"
        if request.url.path.endswith("/get-all-markets/en"):
            return httpx.Response(200, json={"data": {"items": AUTHORITATIVE_MARKETS}})
        if request.url.path.endswith("/get-all-outcomes/en"):
            return httpx.Response(200, json={"data": {"items": AUTHORITATIVE_OUTCOMES}})
        assert request.url.params["sportId_eq"] == "1"
        assert request.url.params["status_in"] == "0"
        return httpx.Response(200, json={"status": "ok", "data": {"items": [event], "relations": relations}})

    class Raw:
        def __init__(self): self.saved = None
        def save_raw_snapshot(self, source, endpoint, payload): self.saved = (source, endpoint, payload)

    async def run():
        raw = Raw()
        source = VaveSource(Settings(vave_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1
        assert len(batches[0].quotes) == 14
        assert batches[0].replace_boards is True
        assert raw.saved[0:2] == ("vave", "event/list:football")
        assert raw.saved[2]["data"]["items"][0]["id"] == 12468547

    asyncio.run(run())
    assert calls[0] == "https://vave.com/robots.txt"
    assert calls[-1].startswith("https://platform.vave.com/api/event/list?")


def test_additional_platform_book_has_its_own_event_detail_url():
    event, relations = fixture()
    quotes = parse_platform_event(
        event, relations, NOW, source_name="slotsgem", bookmaker="SlotsGem", domain="slotsgem.com",
    )
    assert quotes
    assert all(q.bookmaker == "SlotsGem" for q in quotes)
    assert all(
        q.url == "https://slotsgem.com/en/prematch/football/1067901-england-premier-league/12468547-coventry-city-ipswich-town"
        for q in quotes
    )


def test_platform_link_does_not_fall_back_to_homepage_when_slugs_are_missing():
    event, relations = fixture()
    del event["translationSlug"], event["defaultSlug"]
    quotes = parse_platform_event(event, relations, NOW)
    assert quotes
    assert all(q.url is None for q in quotes)


def test_additional_collectors_register_independently(tmp_path):
    from app.main import create_app
    app = create_app(Settings(
        database_path=str(tmp_path / "additional.db"), demo_autoload=False,
        autonomous_collection_enabled=True, collection_sources=("slotsgem", "dragonslots"),
        slotsgem_enabled=True, dragonslots_enabled=True,
    ))
    assert set(app.state.service.sources) == {"slotsgem", "dragonslots"}
    assert all(source.stream_autostart for source in app.state.service.sources.values())
    assert app.state.service.sources["slotsgem"].bookmaker == "SlotsGem"
    assert app.state.service.sources["dragonslots"].bookmaker == "DragonSlots"


def test_softlabs_btts_and_odd_even_match_authoritative_descriptions():
    validate_market_definitions(AUTHORITATIVE_MARKETS, AUTHORITATIVE_OUTCOMES)
    assert MARKETS[503] == ("odd_even", {70: "odd", 72: "even"}, None)
    assert MARKETS[589] == ("btts", {74: "yes", 76: "no"}, None)


def test_softlabs_definition_mismatch_fails_closed():
    invalid = [dict(item) for item in AUTHORITATIVE_MARKETS]
    next(item for item in invalid if item["i"] == 503)["n"] = "Both teams to score"
    with pytest.raises(RuntimeError, match="market 503"):
        validate_market_definitions(invalid, AUTHORITATIVE_OUTCOMES)


def test_all_softlabs_outcomes_are_understood_by_engine():
    from app.markets import outcomes_for_market
    event, relations = fixture()
    quotes = parse_platform_event(event, relations, NOW)
    assert quotes
    for quote in quotes:
        assert quote.outcome in outcomes_for_market(quote.market), (quote.market, quote.outcome)
    assert {quote.outcome for quote in quotes if quote.market == "double_chance"} == {
        "home_draw", "home_away", "draw_away",
    }

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import httpx

from app.config import Settings
from app.main import create_app
from app.sources.betopenly import parse_betopenly_event
from app.sources.bwin import parse_bwin_fixture
from app.sources.divvy import parse_divvy_game
from app.sources.futuur import parse_futuur_question
from app.sources.ladbrokes import parse_ladbrokes_event
from app.sources.pmu import PafSource, parse_pmu_event
from app.sources.predict import PredictSource, parse_predict_market, parse_predict_rsc
from app.sources.spreadex import parse_spreadex_event
from app.sources.wamp import BetGoodwinSource, BetcenterSource, parse_wamp_payload, wamp_topic

NOW = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)
START = "2027-01-01T20:00:00Z"
START_MS = 1798836000000


class Raw:
    def __init__(self):
        self.endpoints = []

    def save_raw_snapshot(self, source, endpoint, payload):
        self.endpoints.append(endpoint)


def test_bwin_maps_draw_option_types_and_exact_event_url():
    fixture = {
        "id": "2:7917599", "name": {"value": "Tottenham Hotspur - Fulham"},
        "isOpenForBetting": True, "fixtureType": "PairGame", "startDate": START,
        "sport": {"name": {"value": "Football"}},
        "competition": {"name": {"value": "Premier League"}},
        "participants": [
            {"properties": {"type": "HomeTeam"}, "name": {"value": "Tottenham Hotspur"}},
            {"properties": {"type": "AwayTeam"}, "name": {"value": "Fulham"}},
        ],
        "optionMarkets": [{
            "parameters": [{"key": "MarketType", "value": "3way"}, {"key": "Period", "value": "RegularTime"}],
            "isMain": True,
            "options": [
                {"status": "Visible", "sourceName": {"value": "1"}, "parameters": {"optionTypes": []}, "price": {"odds": 1.66}},
                {"status": "Visible", "sourceName": {"value": None}, "parameters": {"optionTypes": ["Draw"]}, "price": {"odds": 3.30}},
                {"status": "Visible", "sourceName": {"value": "2"}, "parameters": {"optionTypes": []}, "price": {"odds": 4.20}},
            ],
        }],
    }
    quotes = parse_bwin_fixture(fixture, NOW)
    assert {q.outcome: q.odds for q in quotes} == {"home": Decimal("1.66"), "draw": Decimal("3.3"), "away": Decimal("4.2")}
    assert all(q.url == "https://www.bwin.fr/fr/sports/tournois/tottenham-hotspur-fulham-2:7917599" for q in quotes)


def pmu_event():
    return {
        "id": 1028072704, "sport": "FOOTBALL", "state": "NOT_STARTED", "start": START,
        "homeName": "Villarreal", "awayName": "Getafe", "group": "La Liga",
        "path": [{"name": "Football"}, {"name": "Spain"}, {"name": "La Liga"}],
        "participants": [
            {"name": "Villarreal", "home": True, "scratched": False, "nonRunner": False},
            {"name": "Getafe", "home": False, "scratched": False, "nonRunner": False},
        ],
    }


def pmu_offer():
    return {
        "eventId": 1028072704, "criterion": {"id": 1001159858, "lifetime": "FULL_TIME"},
        "betOfferType": {"id": 2}, "tags": ["MAIN", "OFFERED_PREMATCH"],
        "outcomes": [
            {"type": "OT_ONE", "odds": 1120, "status": "OPEN"},
            {"type": "OT_CROSS", "odds": 7000, "status": "OPEN"},
            {"type": "OT_TWO", "odds": 10500, "status": "OPEN"},
        ],
    }


def test_paf_uses_kambi_prices_and_provider_event_fragment():
    source = PafSource(Settings(paf_enabled=True))
    quotes = parse_pmu_event(
        pmu_event(), [pmu_offer()], NOW, source_name="paf", bookmaker="Paf", url_builder=source.event_url,
    )
    assert {q.outcome: q.odds for q in quotes} == {"home": Decimal("1.12"), "draw": Decimal("7"), "away": Decimal("10.5")}
    assert all(q.url == "https://www.paf.fi/en/vedonlyonti#event/1028072704" for q in quotes)


def test_sporting_index_fixed_odds_and_event_url():
    item = {
        "isHidden": False, "isGreyed": False, "fixedOddsStatus": 1, "inPlayStatus": "S",
        "eventStartTimeMs": START_MS, "teamKit": {"team1Name": "Tottenham", "team2Name": "Fulham"},
        "pricingPageId": 11170368, "name": "Tottenham v Fulham",
    }
    selections = []
    for team, numerator, denominator in [("Tottenham", 3, 4), (None, 13, 5), ("Fulham", 15, 4)]:
        selections.append({
            "market": {"marketName": "Match Result", "allowSpBets": False, "onlySpBets": False},
            "isLinebet": False, "status": 210002, "viewableOnline": 1,
            "team": team, "numerator": numerator, "denominator": denominator,
        })
    quotes = parse_spreadex_event(
        item, selections, "Premier League", NOW, source_name="sporting-index",
        bookmaker="Sporting Index", base_url="https://www.sportingindex.com",
    )
    assert {q.outcome: q.odds for q in quotes} == {"home": Decimal("1.75"), "draw": Decimal("3.6"), "away": Decimal("4.75")}
    assert all(q.url.endswith("/tottenham-v-fulham/fo/p11170368") for q in quotes)


def test_divvy_moneyline_and_json_event_detail():
    game = {
        "id": 5945934, "status": "pending", "isLive": False, "startsAt": START,
        "sport": {"id": "1"}, "league": {"name": "Premier League"},
        "participants": [{"name": "Arsenal"}, {"name": "Chelsea"}],
        "outcomes": [{"betTypeId": 1, "odds": 1.9}, {"betTypeId": 0, "odds": 3.4}, {"betTypeId": 2, "odds": 4.1}],
    }
    quotes = parse_divvy_game(game, NOW)
    assert {q.outcome: q.odds for q in quotes} == {"home": Decimal("1.9"), "draw": Decimal("3.4"), "away": Decimal("4.1")}
    assert all(q.url == "https://api.divvy.bet/games?gameId=5945934&take=1" for q in quotes)


def test_betopenly_profit_multiplier_becomes_decimal_total_price():
    event = {
        "eventId": "event-uuid", "sport": "Soccer", "homeDisplayName": "Arsenal", "awayDisplayName": "Chelsea",
        "league": "premier_league", "date": int(START_MS / 1000), "overUnderLine": 2.5,
        "availableBetTypes": ["OVER", "UNDER"], "overOdds": 0.95, "underOdds": 0.90,
    }
    quotes = parse_betopenly_event(event, NOW)
    assert {q.outcome: q.odds for q in quotes} == {"over": Decimal("1.95"), "under": Decimal("1.90")}
    assert all(q.line == Decimal("2.5") and q.market == "totals" for q in quotes)
    assert all(q.url.endswith("upcoming-preview?eventId=event-uuid") for q in quotes)


def test_futuur_real_money_best_ask_only():
    question = {
        "id": 259158, "slug": "tottenham-hotspur-vs-fulham", "event_type": "soccer_match", "status": "open",
        "is_wagerable": True, "order_book_enabled": True, "real_currency_available": True,
        "event_start_date": START, "event_extra_data": {"home_team": "Tottenham", "away_team": "Fulham"},
        "category": [{"title": "England"}, {"title": "Premier League"}],
        "outcomes": [
            {"id": 1, "title": "Tottenham", "status": "active", "disabled": False},
            {"id": 2, "title": "Draw", "status": "active", "disabled": False},
            {"id": 3, "title": "Fulham", "status": "active", "disabled": False},
        ],
    }
    books = {1: {"ask": [{"price": "0.60"}, {"price": "0.55"}]}, 2: {"ask": [{"price": "0.28"}]}, 3: {"ask": [{"price": "0.22"}]}}
    quotes = parse_futuur_question(question, books, NOW)
    assert {q.outcome: q.odds for q in quotes} == {
        "home": Decimal(1) / Decimal("0.55"), "draw": Decimal(1) / Decimal("0.28"), "away": Decimal(1) / Decimal("0.22"),
    }
    assert all(q.url == "https://futuur.com/q/259158/tottenham-hotspur-vs-fulham" for q in quotes)


def test_ladbrokes_schedule_result_codes_and_url():
    event = {
        "eventInfo": {
            "live": False, "eventData": START_MS, "teamHome": {"description": "CE Santanyi"},
            "teamAway": {"description": "Andratx"}, "meetingDescription": "Copa del Rey",
            "eventCode": "12345", "aliasUrl": "ce-santanyi-andratx",
        },
        "betGroupList": [{"oddGroupList": [{"oddGroupDescription": "MATCH RESULT", "oddList": [
            {"resultCode": 1, "oddValue": 193}, {"resultCode": 2, "oddValue": 330}, {"resultCode": 3, "oddValue": 310},
        ]}]}],
    }
    tab = {"breadCrumbInfo": {"fullUrl": "/calcio/spain/copa-del-rey"}}
    quotes = parse_ladbrokes_event(tab, event, NOW)
    assert {q.outcome: q.odds for q in quotes} == {"home": Decimal("1.93"), "draw": Decimal("3.30"), "away": Decimal("3.10")}
    assert all(q.url == "https://www.ladbrokes.be/en/sports/#!/calcio/spain/copa-del-rey/ce-santanyi-andratx" for q in quotes)


def rsc_market(market_id, outcome, question, enabled=True, market_type="SPORTS_MONEYLINE"):
    node = {"node": {
        "id": str(market_id), "decimalPrecision": 2,
        "category": {
            "id": "epl-tot-ful-2027-01-01", "title": "Tottenham Hotspur FC vs. Fulham FC",
            "startsAt": START, "tags": {"edges": [{"node": {"id": "4"}}, {"node": {"id": "14"}}]},
        },
        "title": outcome.upper(), "question": question, "startsAt": START,
        "marketType": market_type, "status": "REGISTERED", "isTradingEnabled": enabled,
    }}
    return json.dumps(node, separators=(",", ":")).replace('"', '\\"')


def predict_html():
    home = "Will Tottenham Hotspur FC win on 2027-01-01?"
    draw = "Will Tottenham Hotspur FC vs. Fulham FC end in a draw?"
    away = "Will Fulham FC win on 2027-01-01?"
    return "<script>" + "".join([
        rsc_market(4819032, "home", home), rsc_market(4819033, "draw", draw), rsc_market(4819034, "away", away),
        rsc_market(999, "other", "Will another market win?", market_type="SPORTS_EXACT_SCORE"),
    ]) + "</script>"


def test_predict_rsc_isolates_market_nodes_and_best_ask():
    markets = parse_predict_rsc(predict_html())
    assert [m["outcome"] for m in markets] == ["home", "draw", "away"]
    assert all(m["league"] == "EPL" for m in markets)
    quotes = parse_predict_market(markets[0], {"bestAsk": ["0.55", 100]}, NOW)
    assert len(quotes) == 1 and quotes[0].odds == Decimal(1) / Decimal("0.55")
    assert quotes[0].url == "https://predict.fun/market/epl-tot-ful-2027-01-01"
    assert parse_predict_market(markets[0], {"bestAsk": []}, NOW) == []


def wamp_payload():
    match = {
        "_type": "MATCH", "id": "m1", "sportId": "1", "statusId": "1", "startTime": START_MS,
        "homeParticipantId": "h1", "awayParticipantId": "a1", "homeParticipantName": "Tottenham",
        "awayParticipantName": "Fulham", "parentName": "Premier League 2026/2027",
    }
    market = {
        "_type": "MARKET", "id": "mk1", "eventId": "m1", "displayKey": "b69_ep3", "eventPartId": "3",
        "bettingTypeId": "69", "numberOfOutcomes": 3, "isComplete": True, "isClosed": False,
        "isAvailable": True, "groupIds": ["2875"], "groupKeys": ["Home_Draw_Away"],
    }
    records = [match, market]
    for oid, code, participant, odds in [("o1", "home", "h1", 1.75), ("o2", "draw", None, 3.6), ("o3", "away", "a1", 4.6)]:
        outcome = {"_type": "OUTCOME", "id": oid, "statusId": "1", "eventId": "m1", "eventPartId": "3", "headerNameKey": code}
        if participant is not None:
            outcome["paramParticipantId1"] = participant
        records.extend([
            outcome, {"_type": "MARKET_OUTCOME_RELATION", "id": "r" + oid, "marketId": "mk1", "outcomeId": oid},
            {"_type": "BETTING_OFFER", "id": "b" + oid, "outcomeId": oid, "statusId": "1", "isAvailable": True, "isLive": False, "bettingTypeId": "69", "odds": odds},
        ])
    return {"version": "1", "format": "AGGREGATOR", "messageType": "INITIAL_DUMP", "records": records}


def test_wamp_upcoming_three_way_mapping_and_localized_market_key():
    for source, bookmaker, base, path in [
        ("betgoodwin", "BetGoodwin", "https://www.betgoodwin.co.uk", "/en/sport/match"),
        ("betcenter", "Betcenter", "https://www.betcenter.be", "/sports/match"),
    ]:
        quotes = parse_wamp_payload(wamp_payload(), NOW, source, bookmaker, base, path)
        assert {q.outcome: q.odds for q in quotes} == {"home": Decimal("1.75"), "draw": Decimal("3.6"), "away": Decimal("4.6")}
        assert all(q.url == f"{base}{path}/m1" for q in quotes)


def test_wamp_rejects_live_or_mismatched_participant():
    payload = wamp_payload()
    payload["records"][0]["statusId"] = "2"
    assert parse_wamp_payload(payload, NOW, "betgoodwin", "BetGoodwin", "https://www.betgoodwin.co.uk", "/en/sport/match") == []
    payload = wamp_payload()
    payload["records"][0]["homeParticipantId"] = "wrong"
    assert parse_wamp_payload(payload, NOW, "betgoodwin", "BetGoodwin", "https://www.betgoodwin.co.uk", "/en/sport/match") == []


def test_wamp_fetch_waits_for_subscription_and_saves_raw_snapshot():
    class Socket:
        def __init__(self):
            self.sent = []
            self.responses = [json.dumps([2, 1, {}]), json.dumps([65, 16, 99]), json.dumps([50, 17, {}, [], wamp_payload()])]

        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def send(self, raw): self.sent.append(json.loads(raw))
        async def recv(self): return self.responses.pop(0)

    def handler(request):
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")

    async def run():
        socket = Socket()
        raw = Raw()
        source = BetGoodwinSource(Settings(betgoodwin_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw, connection_factory=lambda *args, **kwargs: socket)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3
        assert socket.sent[1][0] == 64 and socket.sent[2][0] == 48
        assert raw.endpoints == ["wamp:next-matches"]
        assert "next-matches-aggregator-groups-overview-top-bets-by-dates" in socket.sent[1][3]

    asyncio.run(run())


def test_predict_fetch_reads_top_of_book_and_raw_snapshots():
    class Socket:
        def __init__(self):
            self.responses = [json.dumps({"type": "M", "topic": f"predictTopOfBook/{mid}", "data": {"bestAsk": [price, 10]}}) for mid, price in [(4819032, "0.55"), (4819033, "0.28"), (4819034, "0.22")]]

        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def send(self, raw): pass
        async def recv(self): return self.responses.pop(0)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, text=predict_html())

    async def run():
        raw = Raw()
        source = PredictSource(Settings(predict_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw, connection_factory=lambda *args, **kwargs: Socket())
        quotes = await source.fetch()
        assert len(quotes) == 3
        assert {q.outcome for q in quotes} == {"home", "draw", "away"}
        assert raw.endpoints == ["markets:sports:rsc", "top-of-book:4819032", "top-of-book:4819033", "top-of-book:4819034"]

    asyncio.run(run())


def test_all_thirty_five_sources_register_without_demo(tmp_path):
    names = [
        "cloudbet_public", "smarkets", "matchbook", "betsson", "shuffle", "duelbits", "betclic", "spreadex",
        "vave", "ivibet", "national_casino", "bizzo", "hellspin", "slotsgem", "dragonslots", "polymarket",
        "winamax", "sx_bet", "maxbet", "twenty_bet", "unibet", "pmu", "vbet", "genybet", "daznbet", "bwin",
        "paf", "sporting_index", "betgoodwin", "betcenter", "predict", "futuur", "divvy", "ladbrokes", "betopenly",
    ]
    settings = replace(Settings(), database_path=str(tmp_path / "registration.db"), demo_autoload=False, **{name + "_enabled": True for name in names})
    app = create_app(settings)
    assert len(app.state.service.sources) == 35
    assert "demo" not in app.state.service.sources
    assert {"bwin", "paf", "sporting-index", "betgoodwin", "betcenter", "predict", "futuur", "divvy", "ladbrokes", "betopenly"}.issubset(app.state.service.sources)


def test_wamp_topic_uses_utc_day_window():
    topic = wamp_topic("4124", "en", datetime(2026, 12, 3, 23, 59, tzinfo=UTC))
    assert topic.endswith("/1/1796256000-1796342399/BOTH/16/2875,2876")

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx

from app.config import Settings
from app.sources.daznbet import DAZNBetSource, parse_daznbet_game
from app.sources.daznbet import competition_slug
from app.sources.pmu import PMUSource, layout_event_ids, parse_pmu_event
from app.sources.daznbet import VbetSource
from app.sources.genybet import GenybetSource, parse_genybet_page
from app.sources.unibet import UnibetSource, discover_unibet_events, parse_unibet_event_page

NOW = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)
START = "2027-01-01T20:15:00Z"


class Raw:
    def __init__(self): self.endpoints = []
    def save_raw_snapshot(self, source, endpoint, payload): self.endpoints.append(endpoint)


def unibet_discovery_html():
    return '''<a class="psel-event__link" href="/paris-football/espagne/laliga/3397532/real-sociedad-vs-real-madrid">
      <p class="psel-event-info__competition">LaLiga</p>
      <span class="psel-opponent__name">Real Sociedad</span><span class="psel-opponent__name">Real Madrid</span>
    </a>'''


def unibet_detail_html():
    outcomes = [
        {"eventId": 3397532, "description": "Real Sociedad", "price": "6,50", "hidden": False, "suspended": False},
        {"eventId": 3397532, "description": "N", "price": "5,50", "hidden": False, "suspended": False},
        {"eventId": 3397532, "description": "Real Madrid", "price": "1,30", "hidden": False, "suspended": False},
    ]
    payload = {"EventsDetail": {"events": [{
        "id": 3397532, "eventKind": "MAIN", "sportCode": "FOOT", "parsedStart": START,
        "opponentA": {"label": "Real Sociedad"}, "opponentB": {"label": "Real Madrid"},
        "path": {"league": {"label": "LaLiga"}},
        "groupedMarkets": [{"markets": [{
            "style": "WIN_DRAW_WIN", "marketTypeId": 1, "periodId": 100, "period": "90 Mins",
            "suspended": False, "outcomes": outcomes,
        }]}],
    }]}}
    return f'<script id="serverApp-state" type="application/json">{json.dumps(payload)}</script>'


def test_unibet_ssr_discovery_utc_main_market_and_link():
    events = discover_unibet_events(unibet_discovery_html())
    assert events == [{"id": "3397532", "home": "Real Sociedad", "away": "Real Madrid", "league": "LaLiga", "url": "https://www.unibet.fr/paris-football/espagne/laliga/3397532/real-sociedad-vs-real-madrid"}]
    quotes = parse_unibet_event_page(unibet_detail_html(), events[0], NOW)
    assert {q.outcome: q.odds for q in quotes} == {"home": Decimal("6.50"), "draw": Decimal("5.50"), "away": Decimal("1.30")}
    assert all(q.starts_at.isoformat() == "2027-01-01T20:15:00+00:00" for q in quotes)


def test_unibet_rejects_suspended_main_outcome():
    html = unibet_detail_html().replace('"suspended": false', '"suspended": true', 1)
    event = discover_unibet_events(unibet_discovery_html())[0]
    assert parse_unibet_event_page(html, event, NOW) == []


def test_unibet_fetch_uses_only_permitted_ssr_and_raw_snapshots():
    def handler(request):
        assert "/services-api/" not in request.url.path and "/lvs-api/" not in request.url.path
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /services-api/\nDisallow: /lvs-api/\nAllow: /\n")
        if request.url.path == "/paris-tous-sports":
            return httpx.Response(200, text=unibet_discovery_html())
        return httpx.Response(200, text=unibet_detail_html())

    async def run():
        raw = Raw()
        source = UnibetSource(Settings(unibet_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3
        assert raw.endpoints == ["home:ssr", "event:3397532:ssr"]

    asyncio.run(run())


def pmu_event():
    return {
        "id": 1028072704, "sport": "FOOTBALL", "state": "NOT_STARTED", "start": START,
        "homeName": "Liverpool", "awayName": "Sunderland", "group": "Premier League",
        "path": [{"name": "Football"}, {"name": "Angleterre"}, {"name": "Premier League"}],
        "participants": [
            {"name": "Liverpool", "termKey": "liverpool", "home": True, "scratched": False, "nonRunner": False},
            {"name": "Sunderland", "termKey": "sunderland", "home": False, "scratched": False, "nonRunner": False},
        ],
    }


def pmu_offer():
    return {
        "eventId": 1028072704, "criterion": {"id": 1001159858, "lifetime": "FULL_TIME"},
        "betOfferType": {"id": 2}, "tags": ["MAIN", "OFFERED_PREMATCH"],
        "outcomes": [
            {"type": "OT_ONE", "odds": 1240, "status": "OPEN"},
            {"type": "OT_CROSS", "odds": 5100, "status": "OPEN"},
            {"type": "OT_TWO", "odds": 8500, "status": "OPEN"},
        ],
    }


def test_pmu_layout_ids_decimal_odds_and_exact_event_url():
    layout = {"content": {"contents": [{"event_id": "1028072704"}, {"nested": [{"event_id": 1028072704}]}]}}
    assert layout_event_ids(layout) == ["1028072704"]
    quotes = parse_pmu_event(pmu_event(), [pmu_offer()], NOW)
    assert {q.outcome: q.odds for q in quotes} == {"home": Decimal("1.24"), "draw": Decimal("5.1"), "away": Decimal("8.5")}
    assert all(q.url == "https://www.pmu.fr/sport/football/angleterre/premier-league/liverpool---sunderland/1028072704" for q in quotes)


def test_pmu_rejects_non_open_or_wrong_market():
    offer = pmu_offer()
    offer["outcomes"][0]["status"] = "SUSPENDED"
    assert parse_pmu_event(pmu_event(), [offer], NOW) == []
    offer = pmu_offer()
    offer["criterion"]["id"] = 123
    assert parse_pmu_event(pmu_event(), [offer], NOW) == []


def test_pmu_fetch_raw_layout_and_betoffer():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if "layout/page" in request.url.path:
            return httpx.Response(200, json={"content": {"event_id": "1028072704"}})
        assert request.url.params["onlyMain"] == "true"
        return httpx.Response(200, json={"events": [pmu_event()], "betOffers": [pmu_offer()]})

    async def run():
        raw = Raw()
        source = PMUSource(Settings(pmu_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3
        assert raw.endpoints == ["layout:landingpage", "betoffer:main"]

    asyncio.run(run())


def make_dazn_response():
    game = {
        "id": 31605766, "sport_alias": "Soccer", "is_live": 0, "is_blocked": 0,
        "team1_name": "Manchester City ", "team2_name": "Leeds United", "start_ts": 1796233500,
        "region_alias": "England",
        "market": {"2569721112": {"type": "P1XP2", "event": {
            "1": {"type": "P1", "name": "Manchester City ", "price": 1.54},
            "2": {"type": "X", "name": "Nul", "price": 3.73},
            "3": {"type": "P2", "name": "Leeds United", "price": 4.50},
        }}},
    }
    return {"data": {"data": {"region": {"2570001": {
        "id": 2570001, "alias": "England", "competition": {"538": {"id": 538, "name": "Premier League ", "game": {"31605766": game}}},
    }}}}}


def test_daznbet_betconstruct_mapping_and_event_url():
    payload = make_dazn_response()
    region = payload["data"]["data"]["region"]["2570001"]
    competition = region["competition"]["538"]
    game = competition["game"]["31605766"]
    quotes = parse_daznbet_game(region, competition, game, NOW)
    assert {q.outcome: q.odds for q in quotes} == {"home": Decimal("1.54"), "draw": Decimal("3.73"), "away": Decimal("4.5")}
    assert all(q.url == "https://www.daznbet.fr/sports/match/Soccer/England/538/31605766" for q in quotes)


def test_daznbet_rejects_team_mismatch():
    payload = make_dazn_response()
    game = payload["data"]["data"]["region"]["2570001"]["competition"]["538"]["game"]["31605766"]
    game["market"]["2569721112"]["event"]["1"]["name"] = "Arsenal"
    assert parse_daznbet_game({}, {"id": 538, "name": "Premier League"}, game, NOW) == []


def test_daznbet_accepts_generic_winner_names_from_rus_locale():
    # vbet.am/rus labels P1/P2 as "W1"/"W2" instead of team names; the typed
    # P1/X/P2 codes still pin the mapping, so these boards must survive.
    payload = make_dazn_response()
    region = payload["data"]["data"]["region"]["2570001"]
    competition = region["competition"]["538"]
    game = competition["game"]["31605766"]
    events = game["market"]["2569721112"]["event"]
    events["1"]["name"] = "W1"
    events["3"]["name"] = "W2"
    quotes = parse_daznbet_game(region, competition, game, NOW)
    assert {q.outcome: q.odds for q in quotes} == {"home": Decimal("1.54"), "draw": Decimal("3.73"), "away": Decimal("4.5")}


def test_daznbet_websocket_fetch_is_one_shot_and_raw():
    payload = make_dazn_response()
    game = payload["data"]["data"]["region"]["2570001"]["competition"]["538"]["game"]["31605766"]
    game["start_ts"] = int(datetime(2027, 1, 1, 20, 15, tzinfo=UTC).timestamp())

    class Socket:
        def __init__(self): self.sent = []; self.responses = [
            json.dumps({"rid": "gobet-session", "code": 0, "data": {"sid": "test"}}),
            json.dumps(dict(payload, rid="gobet-soccer-promoted", code=0)),
            json.dumps(dict(payload, rid="gobet-soccer-live", code=0)),
        ]
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def send(self, raw): self.sent.append(json.loads(raw))
        async def recv(self): return self.responses.pop(0)

    def handler(request):
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")

    async def run():
        socket = Socket()
        raw = Raw()
        source = DAZNBetSource(
            Settings(daznbet_enabled=True), transport=httpx.MockTransport(handler),
            raw_repository=raw, connection_factory=lambda *args, **kwargs: socket,
        )
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3
        assert socket.sent[1]["params"]["subscribe"] is False
        assert socket.sent[2]["params"]["where"]["game"]["is_live"] == 1
        assert raw.endpoints == ["swarm:promoted-soccer", "swarm:live-soccer"]

    asyncio.run(run())


def test_daznbet_stream_finishes_one_poll_to_release_shared_host_lock():
    payload = make_dazn_response()
    game = payload["data"]["data"]["region"]["2570001"]["competition"]["538"]["game"]["31605766"]
    game["start_ts"] = int(datetime(2027, 1, 1, 20, 15, tzinfo=UTC).timestamp())

    class Socket:
        def __init__(self): self.responses = [
            json.dumps({"rid": "gobet-session", "code": 0, "data": {"sid": "test"}}),
            json.dumps(dict(payload, rid="gobet-soccer-promoted", code=0)),
            json.dumps(dict(payload, rid="gobet-soccer-live", code=0)),
        ]
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def send(self, raw): pass
        async def recv(self): return self.responses.pop(0)

    def handler(request):
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")

    async def run():
        source = DAZNBetSource(
            Settings(daznbet_enabled=True, daznbet_poll_interval_seconds=1),
            transport=httpx.MockTransport(handler), connection_factory=lambda *args, **kwargs: Socket(),
        )
        batches = [batch async for batch in source.stream_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3

    asyncio.run(run())


def test_daznbet_accepts_live_game_with_past_kickoff():
    payload = make_dazn_response()
    region = payload["data"]["data"]["region"]["2570001"]
    competition = region["competition"]["538"]
    game = competition["game"]["31605766"]
    game["is_live"] = 1
    game["start_ts"] = int((NOW - timedelta(minutes=25)).timestamp())
    quotes = parse_daznbet_game(region, competition, game, NOW)
    assert {q.outcome for q in quotes} == {"home", "draw", "away"}
    assert all(q.url.endswith("/Soccer/England/538/31605766") for q in quotes)


def test_daznbet_rejects_stale_live_and_missing_prices():
    payload = make_dazn_response()
    region = payload["data"]["data"]["region"]["2570001"]
    competition = region["competition"]["538"]
    game = competition["game"]["31605766"]
    game["is_live"] = 1
    game["start_ts"] = int((NOW - timedelta(hours=7)).timestamp())
    assert parse_daznbet_game(region, competition, game, NOW) == []
    game["start_ts"] = int((NOW - timedelta(minutes=5)).timestamp())
    del game["market"]["2569721112"]["event"]["2"]
    assert parse_daznbet_game(region, competition, game, NOW) == []


def test_daznbet_live_board_gets_quota_before_prematch():
    live_payload = make_dazn_response()
    live_region = live_payload["data"]["data"]["region"]["2570001"]
    live_game = live_region["competition"]["538"]["game"]["31605766"]
    live_game["is_live"] = 1
    # fetch_batches guards against the wall clock, not the test fixture time.
    live_game["start_ts"] = int((datetime.now(UTC) - timedelta(minutes=10)).timestamp())
    prematch_payload = make_dazn_response()
    # Same event ids would collapse; give the prematch board its own event.
    prematch_region = prematch_payload["data"]["data"]["region"]["2570001"]
    prematch_comp = prematch_region["competition"]["538"]
    old_game = prematch_comp["game"]["31605766"]
    old_game["id"] = 99999999
    old_game["start_ts"] = int(datetime(2027, 1, 1, 20, 15, tzinfo=UTC).timestamp())

    class Socket:
        def __init__(self): self.responses = [
            json.dumps({"rid": "gobet-session", "code": 0, "data": {"sid": "test"}}),
            json.dumps(dict(prematch_payload, rid="gobet-soccer-promoted", code=0)),
            json.dumps(dict(live_payload, rid="gobet-soccer-live", code=0)),
        ]
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def send(self, raw): pass
        async def recv(self): return self.responses.pop(0)

    def handler(request):
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")

    async def run():
        source = DAZNBetSource(
            Settings(daznbet_enabled=True, daznbet_max_events=1),
            transport=httpx.MockTransport(handler), connection_factory=lambda *args, **kwargs: Socket(),
        )
        batches = [batch async for batch in source.fetch_batches()]
        quotes = [quote for batch in batches for quote in batch.quotes]
        assert len(quotes) == 3
        assert {quote.source_event_id for quote in quotes} == {"31605766"}

    asyncio.run(run())


def test_vbet_points_at_armenian_event_view_urls():
    payload = make_dazn_response()
    region = payload["data"]["data"]["region"]["2570001"]
    competition = region["competition"]["538"]
    game = competition["game"]["31605766"]
    quotes = parse_daznbet_game(
        region, competition, game, NOW, source_name="vbet", bookmaker="Vbet",
        base_url=VbetSource.base_url, prematch_path=VbetSource.prematch_path,
        live_path=VbetSource.live_path, event_view=VbetSource.event_view,
    )
    assert len(quotes) == 3 and all(q.source == "vbet" for q in quotes)
    assert all(q.url == "https://www.vbet.am/hy/sports/pre-match/event-view/Soccer/England/538/31605766" for q in quotes)
    source = VbetSource(Settings(vbet_max_events=3, daznbet_max_events=20))
    assert source.max_events == 3
    assert source.bookmaker == "Vbet"
    assert source.session_language == "rus"
    assert source.host == "swarm-2.vbet.fr"


def test_vbet_event_view_slug_matches_storefront_links():
    # Reproduce the exact deep link vbet.am renders on its own homepage.
    region = {"id": 1, "alias": "Europe", "name": "Европа"}
    competition = {"id": 566, "name": "Лига Чемпионов УЕФА", "alias": "UEFAChampionsLeague"}
    game = {
        "id": 31673342, "sport_alias": "Soccer", "is_live": 0, "is_blocked": 0,
        "team1_name": "Вильярреал", "team2_name": "ФК Сабах",
        "start_ts": int(datetime(2026, 12, 8, 17, 45, tzinfo=UTC).timestamp()),
        "region_alias": "Europe",
        "market": {"m1": {"type": "P1XP2", "event": {
            "1": {"type": "P1", "name": "W1", "price": 1.1},
            "2": {"type": "X", "name": "Ничья", "price": 7.0},
            "3": {"type": "P2", "name": "W2", "price": 11.0},
        }}},
    }
    quotes = parse_daznbet_game(
        region, competition, game, NOW, source_name="vbet", bookmaker="Vbet",
        base_url=VbetSource.base_url, prematch_path=VbetSource.prematch_path,
        live_path=VbetSource.live_path, event_view=VbetSource.event_view,
    )
    assert len(quotes) == 3
    assert all(q.url == "https://www.vbet.am/hy/sports/pre-match/event-view/Soccer/Europe/566-uefa-champions-league/31673342" for q in quotes)

    game["is_live"] = 1
    game["start_ts"] = int((NOW - timedelta(minutes=20)).timestamp())
    live_quotes = parse_daznbet_game(
        region, competition, game, NOW, source_name="vbet", bookmaker="Vbet",
        base_url=VbetSource.base_url, prematch_path=VbetSource.prematch_path,
        live_path=VbetSource.live_path, event_view=VbetSource.event_view,
    )
    assert all(q.url == "https://www.vbet.am/hy/sports/live/event-view/Soccer/Europe/566-uefa-champions-league/31673342" for q in live_quotes)


def test_competition_slug_derivation():
    assert competition_slug("UEFAChampionsLeague") == "uefa-champions-league"
    assert competition_slug("UEFAEuropaLeague") == "uefa-europa-league"
    assert competition_slug("Hype FC") == "hype-fc"
    assert competition_slug("") == ""
    assert competition_slug("   ") == ""


def test_vbet_robots_survives_geoblock_and_honours_real_policy():
    blocked_page = "<html><head><title>Country was blocked</title></head><body>x</body></html>"

    def run(handler):
        async def scenario():
            source = VbetSource(Settings(vbet_enabled=True))
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                await source._check_robots(client)
            return source._robots_checked
        return asyncio.run(scenario())

    # Geoblocked CDN response: policy independently verified -> collection allowed.
    assert run(lambda request: httpx.Response(403, text=blocked_page)) is True
    # Real robots.txt allowing sports pages.
    assert run(lambda request: httpx.Response(200, text="User-agent: *\nAllow: /\nDisallow: /json/\n")) is True

    # Real robots.txt disallowing everything must still stop the collector.
    def disallow_all(request):
        return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
    try:
        run(disallow_all)
        raised = False
    except RuntimeError:
        raised = True
    assert raised
    # Unknown error status keeps failing loudly.
    try:
        run(lambda request: httpx.Response(503, text="later"))
        raised_server_error = False
    except RuntimeError:
        raised_server_error = True
    assert raised_server_error


def genybet_html():
    return r'''<script>window.__NUXT__=(function(a,b,c){var events=[{id:12463042,label:"Manchester City \u002F Leeds",url:"\u002Fevenement\u002F12463042-manchester-city-leeds",start:"2027-01-01T20:15:00.000+00:00",choices:{question:{label:"Qui va gagner le match ?"},choices:[{status:a,isEmptyChoice:b,oddsDisplay:"1.53",actor:{label:"Manchester City"}},{status:a,isEmptyChoice:b,oddsDisplay:"4.00",actor:{label:"Nul"}},{status:a,isEmptyChoice:b,oddsDisplay:"4.80",actor:{label:"Leeds"}}]}}];}}("",false,1));</script>'''


def test_genybet_text_only_nuxt_parser_and_event_url():
    quotes = parse_genybet_page(genybet_html(), NOW)
    assert {q.outcome: q.odds for q in quotes} == {"home": Decimal("1.53"), "draw": Decimal("4.00"), "away": Decimal("4.80")}
    assert all(q.url == "https://sport.genybet.fr/evenement/12463042-manchester-city-leeds" for q in quotes)


def test_genybet_rejects_non_active_alias_and_missing_market():
    changed = genybet_html().replace('}}("",false,1)', '}}("SUSPENDED",false,1)')
    assert parse_genybet_page(changed, NOW) == []
    changed = genybet_html().replace('oddsDisplay:"4.00"', 'oddsDisplay:""')
    assert parse_genybet_page(changed, NOW) == []


def test_genybet_fetch_raw_ssr_without_javascript_execution():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, text=genybet_html(), headers={"content-type": "text/html"})

    async def run():
        raw = Raw()
        source = GenybetSource(Settings(genybet_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3
        assert raw.endpoints == ["premier-league:nuxt-ssr"]

    asyncio.run(run())


def test_all_ten_new_sources_register_with_bounded_workers(tmp_path):
    from app.main import create_app
    app = create_app(Settings(
        database_path=str(tmp_path / "ten.db"), demo_autoload=False,
        autonomous_collection_enabled=True, collection_max_parallel=10,
        polymarket_enabled=True, winamax_enabled=True, sx_bet_enabled=True, maxbet_enabled=True,
        twenty_bet_enabled=True, unibet_enabled=True, pmu_enabled=True,
        vbet_enabled=True, genybet_enabled=True, daznbet_enabled=True,
    ))
    assert set(app.state.service.sources) == {
        "polymarket", "winamax", "sx-bet", "maxbet", "20bet", "unibet", "pmu", "vbet", "genybet", "daznbet",
    }
    assert app.state.service.health()["collection"]["max_parallel"] == 10
    assert all(source.stream_autostart for source in app.state.service.sources.values())



def test_full_production_allowlist_has_25_bounded_sources(tmp_path):
    from app.main import create_app
    names = (
        "cloudbet-public", "smarkets", "matchbook", "betsson", "shuffle", "duelbits", "betclic", "spreadex",
        "vave", "ivibet", "national-casino", "bizzo", "hellspin", "slotsgem", "dragonslots",
        "polymarket", "winamax", "sx-bet", "maxbet", "20bet", "unibet", "pmu", "vbet", "genybet", "daznbet",
    )
    app = create_app(Settings(
        database_path=str(tmp_path / "twenty-five.db"), demo_autoload=False,
        autonomous_collection_enabled=True, collection_sources=names, collection_max_parallel=25,
        cloudbet_public_enabled=True, smarkets_enabled=True, matchbook_enabled=True,
        betsson_enabled=True, shuffle_enabled=True, duelbits_enabled=True, betclic_enabled=True, spreadex_enabled=True,
        vave_enabled=True, ivibet_enabled=True, national_casino_enabled=True, bizzo_enabled=True,
        hellspin_enabled=True, slotsgem_enabled=True, dragonslots_enabled=True,
        polymarket_enabled=True, winamax_enabled=True, sx_bet_enabled=True, maxbet_enabled=True,
        twenty_bet_enabled=True, unibet_enabled=True, pmu_enabled=True,
        vbet_enabled=True, genybet_enabled=True, daznbet_enabled=True,
    ))
    assert set(app.state.service.sources) == set(names)
    assert len(app.state.service.sources) == 25
    assert app.state.service.health()["collection"]["max_parallel"] == 25
    assert all(source.stream_autostart for source in app.state.service.sources.values())

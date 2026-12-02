import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import httpx

from app.config import Settings
from app.sources.betclic import BetclicSource, discover_betclic_events, parse_betclic_event_page

NOW = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)
CARD = '''
<a class="cardEvent" href="/football-sfootball/espagne-laliga-c7/real-sociedad-real-madrid-m1288131809673216">
  <div data-qa="event-card" data-match-id="1288131809673216">
    <div data-qa="event-info-competition-name">Espagne LaLiga • J23</div>
    <div data-qa="contestant-1-label"> Real Sociedad </div>
    <div data-qa="scoreboard-date"></div><div data-qa="scoreboard-hour"> 19:00 </div>
    <div data-qa="contestant-2-label"> Real Madrid </div>
  </div>
</a>
<a class="topMultipleCard_event" href="/football-sfootball/angl-premier-league-c3/coventry-ipswich-m1287129771573248">Coventry 2,33</a>
'''
DETAIL = '''
{"matchDateUtc":"2026-12-02T18:00:00.0000000Z","mainSelections":[
 {"name":"Real Sociedad","odds":6.4,"status":1,"isLive":false},
 {"name":"Nul","odds":5.75,"status":1,"isLive":false},
 {"name":"Real Madrid","odds":1.34,"status":1,"isLive":false}
]}
'''


def test_betclic_detail_page_provides_utc_and_current_1x2_prices():
    event = discover_betclic_events(CARD)[0]
    quotes = parse_betclic_event_page(DETAIL, event, NOW)
    assert len(quotes) == 3
    assert [q.odds for q in quotes] == [Decimal("6.4"), Decimal("5.75"), Decimal("1.34")]
    assert [q.outcome for q in quotes] == ["home", "draw", "away"]
    assert all(q.starts_at.isoformat() == "2026-12-02T18:00:00+00:00" for q in quotes)
    assert all(q.url == "https://www.betclic.fr/football-sfootball/espagne-laliga-c7/real-sociedad-real-madrid-m1288131809673216" for q in quotes)


def test_betclic_skips_live_or_missing_utc_instead_of_guessing():
    event = discover_betclic_events(CARD)[0]
    assert parse_betclic_event_page(DETAIL.replace('"isLive":false', '"isLive":true'), event, NOW) == []
    assert parse_betclic_event_page(DETAIL.replace('"matchDateUtc":"2026-12-02T18:00:00.0000000Z",', ''), event, NOW) == []


def test_betclic_fetch_uses_only_allowed_html_without_query_string():
    calls = []

    def handler(request):
        assert not request.url.query
        calls.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /*?*\n")
        if request.url.path == "/":
            return httpx.Response(200, text=CARD)
        return httpx.Response(200, text=DETAIL)

    class Raw:
        def __init__(self): self.endpoints = []
        def save_raw_snapshot(self, source, endpoint, payload): self.endpoints.append(endpoint)

    async def run():
        raw = Raw()
        source = BetclicSource(Settings(betclic_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3
        assert raw.endpoints == ["home:ssr", "event:1288131809673216"]

    asyncio.run(run())
    assert calls[0] == "https://www.betclic.fr/robots.txt"
    assert calls[1] == "https://www.betclic.fr/"
    assert calls[2].endswith("real-sociedad-real-madrid-m1288131809673216")


def test_new_collectors_register_independently(tmp_path):
    from app.main import create_app
    app = create_app(Settings(
        database_path=str(tmp_path / "new.db"), demo_autoload=False,
        autonomous_collection_enabled=True, collection_sources=("duelbits", "betclic"),
        duelbits_enabled=True, betclic_enabled=True,
    ))
    assert set(app.state.service.sources) == {"duelbits", "betclic"}
    assert all(source.stream_autostart for source in app.state.service.sources.values())

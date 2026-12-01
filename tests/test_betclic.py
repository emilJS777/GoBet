import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import httpx

from app.config import Settings
from app.sources.betclic import BetclicSource, parse_betclic_html

NOW = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)
CARD = '''
<a class="cardEvent" href="/football-sfootball/espagne-laliga-c7/real-sociedad-real-madrid-m1288131809673216">
  <div data-qa="event-card" data-match-id="1288131809673216">
    <div data-qa="event-info-competition-name">Espagne LaLiga • J23</div>
    <div data-qa="contestant-1-label"> Real Sociedad </div>
    <div data-qa="scoreboard-date"> Demain </div><div data-qa="scoreboard-hour"> 18:00 </div>
    <div data-qa="contestant-2-label"> Real Madrid </div>
    <button data-qa="market-selection"><span data-qa="odds-label">Real Sociedad</span><span data-qa="odds-value">5,75</span></button>
    <button data-qa="market-selection"><span data-qa="odds-label">Nul</span><span data-qa="odds-value">5,25</span></button>
    <button data-qa="market-selection"><span data-qa="odds-label">Real Madrid</span><span data-qa="odds-value">1,37</span></button>
  </div>
</a>
<a class="topMultipleCard_event" href="/football-sfootball/angl-premier-league-c3/coventry-ipswich-m1287129771573248">Coventry 2,33</a>
'''


def test_betclic_ssr_card_parses_decimal_prices_teams_start_and_event_url():
    quotes = parse_betclic_html(CARD, NOW)
    assert len(quotes) == 3
    assert [q.odds for q in quotes] == [Decimal("5.75"), Decimal("5.25"), Decimal("1.37")]
    assert [q.outcome for q in quotes] == ["home", "draw", "away"]
    assert all(q.starts_at.isoformat() == "2026-12-02T18:00:00+00:00" for q in quotes)
    assert all(q.url == "https://www.betclic.fr/football-sfootball/espagne-laliga-c7/real-sociedad-real-madrid-m1288131809673216" for q in quotes)


def test_betclic_skips_unsupported_calendar_instead_of_guessing():
    html = CARD.replace("Demain", "Vendredi")
    assert parse_betclic_html(html, NOW) == []


def test_betclic_fetch_uses_only_allowed_html_without_query_string():
    calls = []

    def handler(request):
        assert not request.url.query
        calls.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /*?*\n")
        return httpx.Response(200, text=CARD)

    class Raw:
        def __init__(self): self.saved = None
        def save_raw_snapshot(self, source, endpoint, payload): self.saved = (source, endpoint, payload)

    async def run():
        raw = Raw()
        source = BetclicSource(Settings(betclic_enabled=True), transport=httpx.MockTransport(handler), raw_repository=raw)
        batches = [batch async for batch in source.fetch_batches()]
        assert len(batches) == 1 and len(batches[0].quotes) == 3
        assert raw.saved[0:2] == ("betclic", "home:ssr")

    asyncio.run(run())
    assert calls == ["https://www.betclic.fr/robots.txt", "https://www.betclic.fr/"]


def test_new_collectors_register_independently(tmp_path):
    from app.main import create_app
    app = create_app(Settings(
        database_path=str(tmp_path / "new.db"), demo_autoload=False,
        autonomous_collection_enabled=True, collection_sources=("duelbits", "betclic"),
        duelbits_enabled=True, betclic_enabled=True,
    ))
    assert set(app.state.service.sources) == {"duelbits", "betclic"}
    assert all(source.stream_autostart for source in app.state.service.sources.values())

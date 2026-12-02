from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://sx.bet"
LEAGUE_SLUG = "english-premier-league"
PAGE_URL = f"{BASE_URL}/soccer/{LEAGUE_SLUG}"
ROBOTS_URL = f"{BASE_URL}/robots.txt"


def _price(value) -> Decimal | None:
    try:
        probability = Decimal(str(value)) / Decimal(10**18)
        odds = Decimal(100) / (Decimal(100) - probability)
    except (InvalidOperation, TypeError, ValueError, ZeroDivisionError):
        return None
    if not Decimal(0) <= probability < Decimal(100) or not Decimal(1) < odds <= Decimal(1000):
        return None
    return odds


def discover_sxbet_fixtures(html: str) -> tuple[str, list[dict]]:
    soup = BeautifulSoup(html, "html.parser")
    node = soup.find("script", id="__NEXT_DATA__")
    if node is None or not node.string:
        raise RuntimeError("SX Bet __NEXT_DATA__ is missing")
    try:
        payload = json.loads(node.string)
        seed = payload["props"]["pageProps"]["seo"]["seed"]
        league_slug = seed["leagueSlug"]
        days = seed["league"]["1X2"]["days"]
        if not re.fullmatch(r"[a-z0-9-]+", league_slug) or not isinstance(days, list):
            raise TypeError
        fixtures = [fixture for day in days for fixture in day.get("fixtures", []) if isinstance(fixture, dict)]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise RuntimeError("SX Bet returned an invalid SSR league response") from None
    return league_slug, fixtures


def parse_sxbet_fixture(fixture: dict, league_slug: str, received_at: datetime) -> list[Quote]:
    try:
        if fixture.get("status") != 1 or fixture.get("sportId") != 5:
            return []
        event_id = str(fixture["eventId"])
        home = str(fixture["teamOne"])
        away = str(fixture["teamTwo"])
        league = str(fixture["leagueLabel"])
        starts_at = datetime.fromisoformat(str(fixture["gameTime"]).replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return []
    if not event_id or not home or not away or starts_at <= received_at or not re.fullmatch(r"[a-z0-9-]+", league_slug):
        return []
    prices: dict[str, Decimal] = {}
    expected = {
        "TEAM_ONE_1X2": ("home", home),
        "TIE_1X2": ("draw", "Tie"),
        "TEAM_TWO_1X2": ("away", away),
    }
    for market in fixture.get("markets", []):
        definition = expected.get(market.get("marketType"))
        if definition is None:
            continue
        outcome, expected_name = definition
        if (
            market.get("betGroup") != "1X2" or market.get("outcomeOneName") != expected_name
            or "CLOB" not in market.get("tradingModes", []) or outcome in prices
        ):
            return []
        odds = _price(market.get("bestOddsOutcomeTwo"))
        if odds is None:
            return []
        prices[outcome] = odds
    if set(prices) != {"home", "draw", "away"}:
        return []
    event_url = f"{BASE_URL}/soccer/{league_slug}/event/{event_id}/1X2"
    return [Quote(
        source="sx-bet", bookmaker="SX Bet", source_event_id=event_id,
        sport="soccer", league=league, home_team=home, away_team=away,
        starts_at=starts_at, market="moneyline_3way", outcome=outcome, odds=odds,
        period="full_time", collected_at=received_at, url=event_url,
    ) for outcome, odds in prices.items()]


class SXBetSource:
    name = "sx-bet"
    bookmaker = "SX Bet"
    host = "sx.bet"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.sx_bet_max_events
        self.poll_interval = max(1, settings.sx_bet_poll_interval_seconds)
        self.stream_autostart = settings.sx_bet_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._robots_checked = False

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get(ROBOTS_URL)
        if response.status_code != 200:
            raise RuntimeError(f"SX Bet robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", PAGE_URL):
            raise RuntimeError("SX Bet robots.txt disallows league collection")
        self._robots_checked = True

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=45, follow_redirects=True, transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "text/html"},
            ) as client:
                await self._check_robots(client)
                try:
                    response = await client.get(PAGE_URL)
                    response.raise_for_status()
                except httpx.HTTPStatusError as error:
                    raise RuntimeError(f"SX Bet returned HTTP {error.response.status_code}") from None
                except httpx.RequestError as error:
                    raise RuntimeError(f"SX Bet network error: {type(error).__name__}") from None
                if len(response.content) > 5_000_000:
                    raise RuntimeError("SX Bet HTML exceeds 5 MB")
                html = response.text
                league_slug, fixtures = discover_sxbet_fixtures(html)
                if self.raw_repository is not None:
                    self.raw_repository.save_raw_snapshot(self.name, "league:english-premier-league:ssr", {"content_type": "text/html", "html": html})
            received_at = datetime.now(UTC)
            seen_boards: set[Board] = set()
            for fixture in fixtures[: self.max_events]:
                event_id = str(fixture.get("eventId") or fixture.get("id") or "")
                if not event_id:
                    continue
                board = Board(self.name, self.bookmaker, event_id)
                seen_boards.add(board)
                quotes = parse_sxbet_fixture(fixture, league_slug, received_at)
                yield QuoteBatch(tuple(quotes), replace_boards=True, clear_boards=() if quotes else (board,))
            for board in self._active_boards - seen_boards:
                yield QuoteBatch((), replace_boards=True, clear_boards=(board,))
            self._active_boards = seen_boards

    async def fetch(self) -> list[Quote]:
        return [quote async for batch in self.fetch_batches() for quote in batch.quotes]

    async def stream_batches(self):
        while True:
            async for batch in self.fetch_batches():
                yield batch
            await asyncio.sleep(self.poll_interval)

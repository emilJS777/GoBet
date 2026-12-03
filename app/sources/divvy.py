from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://divvy.bet"
API_URL = "https://api.divvy.bet/games"


def _price(value) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def divvy_event_url(game: dict) -> str:
    return f"{API_URL}?gameId={game['id']}&take=1"


def parse_divvy_game(game: dict, received_at: datetime) -> list[Quote]:
    try:
        if game.get("status") != "pending" or game.get("isLive") is not False:
            return []
        event_id = str(game["id"])
        starts_at = datetime.fromisoformat(str(game["startsAt"]).replace("Z", "+00:00"))
        league = str(game["league"]["name"])
        participants = game["participants"]
        if len(participants) != 2:
            return []
        home = str(participants[0]["name"])
        away = str(participants[1]["name"])
    except (KeyError, TypeError, ValueError):
        return []
    if not home or not away or not league or starts_at <= received_at:
        return []
    prices: dict[str, Decimal] = {}
    for outcome in game.get("outcomes", []):
        code = {0: "draw", 1: "home", 2: "away"}.get(outcome.get("betTypeId"))
        if code is None:
            continue
        price = _price(outcome.get("odds"))
        if price is None or code in prices:
            return []
        prices[code] = price
    if set(prices) not in ({"home", "away"}, {"home", "draw", "away"}):
        return []
    event_url = divvy_event_url(game)
    market = "moneyline_3way" if "draw" in prices else "moneyline_2way"
    return [Quote(
        source="divvy", bookmaker="Divvy Bet", source_event_id=event_id,
        sport="basketball" if str(game.get("sport", {}).get("id")) == "3" else "soccer",
        league=league, home_team=home, away_team=away,
        starts_at=starts_at, market=market, outcome=outcome, odds=odds,
        period="full_time", collected_at=received_at, url=event_url,
    ) for outcome, odds in prices.items()]


class DivvySource:
    name = "divvy"
    bookmaker = "Divvy Bet"
    host = "api.divvy.bet"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.divvy_max_events
        self.poll_interval = max(1, settings.divvy_poll_interval_seconds)
        self.stream_autostart = settings.divvy_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._robots_checked = False

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get(f"{BASE_URL}/robots.txt")
        if response.status_code == 404:
            self._robots_checked = True
            return
        if response.status_code != 200:
            raise RuntimeError(f"Divvy robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", BASE_URL) or not parser.can_fetch("GoBetCollector", API_URL):
            raise RuntimeError("Divvy robots.txt disallows game collection")
        self._robots_checked = True

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=45, follow_redirects=True, transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"},
            ) as client:
                await self._check_robots(client)
                try:
                    response = await client.get(API_URL, params={"sportId": "", "leagueId": "", "search": "", "tag": "", "skip": 0, "take": 50})
                    response.raise_for_status()
                except httpx.HTTPStatusError as error:
                    raise RuntimeError(f"Divvy returned HTTP {error.response.status_code}") from None
                except httpx.RequestError as error:
                    raise RuntimeError(f"Divvy network error: {type(error).__name__}") from None
                if len(response.content) > 5_000_000:
                    raise RuntimeError("Divvy payload exceeds 5 MB")
                try:
                    payload = response.json()
                    games = payload["items"]
                    if not isinstance(games, list):
                        raise TypeError
                except (ValueError, KeyError, TypeError):
                    raise RuntimeError("Divvy returned an invalid games response") from None
                if self.raw_repository is not None:
                    self.raw_repository.save_raw_snapshot(self.name, "games:upcoming", payload)
            received_at = datetime.now(UTC)
            seen_boards: set[Board] = set()
            for game in games[: self.max_events]:
                board = Board(self.name, self.bookmaker, str(game.get("id")))
                seen_boards.add(board)
                quotes = parse_divvy_game(game, received_at)
                yield QuoteBatch(tuple(quotes), replace_boards=True, clear_boards=() if quotes else (board,))
            for board in self._active_boards - seen_boards:
                yield QuoteBatch((), replace_boards=True, clear_boards=(board,))
            self._active_boards = seen_boards

    async def fetch(self) -> list[Quote]:
        return [quote async for batch in self.fetch_batches() for quote in batch.quotes]

    async def stream_batches(self):
        async for batch in self.fetch_batches():
            yield batch
        await asyncio.sleep(self.poll_interval)

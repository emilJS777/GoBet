from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://betopenly.com"
API_URL = "https://api.betopenly.com/v1/events/GAME/upcoming-preview"


def _price(value) -> Decimal | None:
    try:
        price = Decimal(1) + Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def betopenly_event_url(event: dict) -> str:
    return f"{API_URL}?eventId={event['eventId']}"


def parse_betopenly_event(event: dict, received_at: datetime) -> list[Quote]:
    try:
        if event.get("sport") != "Soccer":
            return []
        event_id = str(event["eventId"])
        home = str(event["homeDisplayName"])
        away = str(event["awayDisplayName"])
        league = str(event["league"]).replace("_", " ").title()
        starts_at = datetime.fromtimestamp(int(event["date"]), UTC)
        line = Decimal(str(event["overUnderLine"]))
        bet_types = set(event.get("availableBetTypes", []))
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError):
        return []
    if not home or not away or starts_at <= received_at or not {"OVER", "UNDER"}.issubset(bet_types):
        return []
    prices = {"over": _price(event.get("overOdds")), "under": _price(event.get("underOdds"))}
    if any(price is None for price in prices.values()):
        return []
    return [Quote(
        source="betopenly", bookmaker="BetOpenly", source_event_id=event_id,
        sport="soccer", league=league, home_team=home, away_team=away,
        starts_at=starts_at, market="totals", outcome=outcome, odds=odds, line=line,
        period="full_time", collected_at=received_at, url=betopenly_event_url(event),
    ) for outcome, odds in prices.items()]


class BetOpenlySource:
    name = "betopenly"
    bookmaker = "BetOpenly"
    host = "api.betopenly.com"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.betopenly_max_events
        self.poll_interval = max(1, settings.betopenly_poll_interval_seconds)
        self.stream_autostart = settings.betopenly_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._robots_checked = False

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get(f"{BASE_URL}/robots.txt")
        if response.status_code == 404 or "text/html" in response.headers.get("content-type", ""):
            self._robots_checked = True
            return
        if response.status_code != 200:
            raise RuntimeError(f"BetOpenly robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", BASE_URL) or not parser.can_fetch("GoBetCollector", API_URL):
            raise RuntimeError("BetOpenly robots.txt disallows event collection")
        self._robots_checked = True

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=45, follow_redirects=True, transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"},
            ) as client:
                await self._check_robots(client)
                try:
                    response = await client.get(API_URL)
                    response.raise_for_status()
                except httpx.HTTPStatusError as error:
                    raise RuntimeError(f"BetOpenly returned HTTP {error.response.status_code}") from None
                except httpx.RequestError as error:
                    raise RuntimeError(f"BetOpenly network error: {type(error).__name__}") from None
                if len(response.content) > 5_000_000:
                    raise RuntimeError("BetOpenly payload exceeds 5 MB")
                try:
                    events = response.json()
                    if not isinstance(events, list):
                        raise TypeError
                except (ValueError, TypeError):
                    raise RuntimeError("BetOpenly returned an invalid event response") from None
                if self.raw_repository is not None:
                    self.raw_repository.save_raw_snapshot(self.name, "events:upcoming-preview", events)
            received_at = datetime.now(UTC)
            seen_boards: set[Board] = set()
            for event in events[: self.max_events]:
                board = Board(self.name, self.bookmaker, str(event.get("eventId")))
                seen_boards.add(board)
                quotes = parse_betopenly_event(event, received_at)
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

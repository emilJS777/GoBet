from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://polymarket.com"
EVENTS_URL = "https://gamma-api.polymarket.com/events"
ROBOTS_URL = f"{BASE_URL}/robots.txt"
PAGE_URL = f"{BASE_URL}/event/epl-bre-ars-2026-12-02"


def _timestamp(value) -> datetime | None:
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return result if result.tzinfo is not None else None


def _yes_ask(market: dict) -> Decimal | None:
    try:
        outcomes = json.loads(market.get("outcomes", ""))
        if outcomes != ["Yes", "No"]:
            return None
        ask = Decimal(str(market["bestAsk"]))
        odds = Decimal(1) / ask
    except (InvalidOperation, KeyError, TypeError, ValueError, ZeroDivisionError, json.JSONDecodeError):
        return None
    if not Decimal(0) < ask < Decimal(1) or not Decimal(1) < odds <= Decimal(1000):
        return None
    return odds


def parse_polymarket_event(event: dict, received_at: datetime) -> list[Quote]:
    if (
        event.get("parentEventId") is not None
        or event.get("active") is not True
        or event.get("closed") is not False
        or not any(str(tag.get("slug", "")).casefold() == "soccer" for tag in event.get("tags", []) if isinstance(tag, dict))
    ):
        return []
    teams = event.get("teams")
    if not isinstance(teams, list) or len(teams) != 2:
        return []
    home_data = next((team for team in teams if team.get("ordering") == "home"), None)
    away_data = next((team for team in teams if team.get("ordering") == "away"), None)
    if not home_data or not away_data:
        return []
    home = str(home_data.get("name") or home_data.get("alias") or "")
    away = str(away_data.get("name") or away_data.get("alias") or "")
    event_id = str(event.get("id") or "")
    slug = str(event.get("slug") or "")
    starts_at = _timestamp(event.get("startTime") or event.get("endDate"))
    if not home or not away or not event_id or not re.fullmatch(r"[a-z0-9-]+", slug) or starts_at is None or starts_at <= received_at:
        return []
    prices: dict[str, Decimal] = {}
    for market in event.get("markets", []):
        if not isinstance(market, dict) or market.get("sportsMarketType") != "moneyline":
            continue
        if (
            market.get("active") is not True or market.get("closed") is not False
            or market.get("acceptingOrders") is not True or market.get("enableOrderBook") is not True
            or market.get("line") is not None
        ):
            continue
        title = str(market.get("groupItemTitle") or "")
        if title == home:
            outcome = "home"
        elif title == away:
            outcome = "away"
        elif title == f"Draw ({home} vs. {away})":
            outcome = "draw"
        else:
            continue
        if outcome in prices:
            return []
        odds = _yes_ask(market)
        if odds is None:
            return []
        prices[outcome] = odds
    if set(prices) != {"home", "draw", "away"}:
        return []
    league = str((event.get("sport") or {}).get("name") or "Football")
    event_url = f"{BASE_URL}/event/{slug}"
    return [Quote(
        source="polymarket", bookmaker="Polymarket", source_event_id=event_id,
        sport="soccer", league=league, home_team=home, away_team=away,
        starts_at=starts_at, market="moneyline_3way", outcome=outcome, odds=odds,
        period="full_time", collected_at=received_at, url=event_url,
    ) for outcome, odds in prices.items()]


class PolymarketSource:
    name = "polymarket"
    bookmaker = "Polymarket"
    host = "gamma-api.polymarket.com"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.polymarket_max_events
        self.poll_interval = max(1, settings.polymarket_poll_interval_seconds)
        self.stream_autostart = settings.polymarket_stream_enabled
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
            raise RuntimeError(f"Polymarket robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", PAGE_URL):
            raise RuntimeError("Polymarket robots.txt disallows event collection")
        self._robots_checked = True

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=45, follow_redirects=True, transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"},
            ) as client:
                await self._check_robots(client)
                try:
                    response = await client.get(EVENTS_URL, params={
                        "closed": "false", "limit": str(max(10, min(50, self.max_events))),
                        "order": "volume24hr", "ascending": "false", "tag_slug": "soccer",
                    })
                    response.raise_for_status()
                except httpx.HTTPStatusError as error:
                    raise RuntimeError(f"Polymarket returned HTTP {error.response.status_code}") from None
                except httpx.RequestError as error:
                    raise RuntimeError(f"Polymarket network error: {type(error).__name__}") from None
                if len(response.content) > 8_000_000:
                    raise RuntimeError("Polymarket payload exceeds 8 MB")
                try:
                    events = response.json()
                    if not isinstance(events, list):
                        raise TypeError
                except (ValueError, TypeError):
                    raise RuntimeError("Polymarket returned an invalid event response") from None
                if self.raw_repository is not None:
                    self.raw_repository.save_raw_snapshot(self.name, "events:sports", events)
            received_at = datetime.now(UTC)
            candidates = [
                event for event in events
                if isinstance(event, dict) and event.get("parentEventId") is None and event.get("id") is not None
                and any(str(tag.get("slug", "")).casefold() == "soccer" for tag in event.get("tags", []) if isinstance(tag, dict))
            ]
            seen_boards: set[Board] = set()
            for event in candidates[: self.max_events]:
                board = Board(self.name, self.bookmaker, str(event["id"]))
                seen_boards.add(board)
                quotes = parse_polymarket_event(event, received_at)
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

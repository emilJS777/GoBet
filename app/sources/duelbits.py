from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import quote
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch
from .concurrency import as_completed_bounded

BASE_URL = "https://duelbits.com"
API_BASE = f"{BASE_URL}/ws/betradar"
PAGE_URL = f"{BASE_URL}/en/sportsbook/home/soccer"
MARKET_IDS = "1,10,11,16,18,26,29"
MARKET_TYPES = {
    "1": ("1x2", "moneyline_3way", {1: "home", 2: "draw", 3: "away"}, None),
    "10": ("double chance", "double_chance", {9: "home_draw", 10: "home_away", 11: "draw_away"}, None),
    "11": ("draw no bet", "draw_no_bet", {4: "home", 5: "away"}, None),
    "16": ("handicap", "asian_handicap", {1714: "home", 1715: "away"}, "handicap"),
    "18": ("total", "totals", {12: "over", 13: "under"}, "total"),
    "26": ("odd/even", "odd_even", {70: "odd", 72: "even"}, None),
    "29": ("both teams to score", "btts", {74: "yes", 76: "no"}, None),
}


def _price(value) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal("1") < price <= Decimal("1000") else None


def _total_line(outcomes: list[dict]) -> Decimal | None:
    lines = set()
    for outcome in outcomes:
        match = re.fullmatch(r"(?:over|under)\s+(-?\d+(?:\.\d+)?)", str(outcome.get("name", "")).casefold())
        if not match:
            return None
        lines.add(Decimal(match.group(1)))
    return lines.pop() if len(lines) == 1 else None


def _signed_line(name: str) -> Decimal | None:
    match = re.search(r"\(([+-]?\d+(?:\.\d+)?)\)$", name)
    return Decimal(match.group(1)) if match else None


def _handicap_line(outcomes: list[dict]) -> Decimal | None:
    by_id = {int(outcome["extId"]): outcome for outcome in outcomes}
    if set(by_id) != {1714, 1715}:
        return None
    home = _signed_line(str(by_id[1714].get("name", "")))
    away = _signed_line(str(by_id[1715].get("name", "")))
    if home is None or away is None or away != -home:
        return None
    return home


def duelbits_event_url(event: dict) -> str | None:
    match = re.fullmatch(r"sr:match:(\d+)", str(event.get("id", "")))
    competitors = event.get("competitors") or []
    home = next((item for item in competitors if item.get("qualifier") == "home"), None)
    away = next((item for item in competitors if item.get("qualifier") == "away"), None)
    if not match or not home or not away:
        return None
    home_slug = quote(str(home["name"]).replace(" ", "-"), safe="-&")
    away_slug = quote(str(away["name"]).replace(" ", "-"), safe="-&")
    return f"{BASE_URL}/en/sportsbook/soccer/match/{match.group(1)}-{home_slug}-vs-{away_slug}"


def parse_duelbits_event(event: dict, groups: list[dict], received_at: datetime) -> list[Quote]:
    competitors = event.get("competitors") or []
    home = next((item for item in competitors if item.get("qualifier") == "home"), None)
    away = next((item for item in competitors if item.get("qualifier") == "away"), None)
    if not home or not away or event.get("state") != "upcoming" or event.get("status") != "not_started":
        return []
    try:
        starts_at = datetime.fromisoformat(event["startTime"].replace("Z", "+00:00"))
        event_id = str(event["id"])
        league = str(event["tournament"]["name"])
    except (KeyError, TypeError, ValueError):
        return []
    event_url = duelbits_event_url(event)
    result: list[Quote] = []
    seen: set[tuple[str, Decimal | None, str]] = set()
    for group in groups:
        definition = MARKET_TYPES.get(str(group.get("marketId")))
        if not definition or "regular_play" not in group.get("groups", []):
            continue
        expected_name, canonical, outcome_map, line_kind = definition
        if str(group.get("name", "")).casefold() != expected_name:
            continue  # Fail closed if a numeric ID ever changes its meaning.
        for market in group.get("markets") or []:
            if market.get("status") != "active":
                continue
            outcomes = market.get("outcomes") or []
            if {int(item["extId"]) for item in outcomes} != set(outcome_map):
                continue
            line = _total_line(outcomes) if line_kind == "total" else _handicap_line(outcomes) if line_kind == "handicap" else None
            if line_kind and line is None:
                continue
            parsed: dict[str, Decimal] = {}
            for item in outcomes:
                if item.get("active") is not True:
                    parsed = {}
                    break
                price = _price(item.get("odds"))
                if price is None:
                    parsed = {}
                    break
                parsed[outcome_map[int(item["extId"])]] = price
            if not parsed:
                continue
            for outcome, price in parsed.items():
                key = (canonical, line, outcome)
                if key in seen:
                    continue
                seen.add(key)
                result.append(Quote(
                    source="duelbits",
                    bookmaker="Duelbits",
                    source_event_id=event_id,
                    sport="soccer",
                    league=league,
                    home_team=str(home["name"]),
                    away_team=str(away["name"]),
                    starts_at=starts_at,
                    market=canonical,
                    outcome=outcome,
                    odds=price,
                    line=line,
                    period="full_time",
                    collected_at=received_at,
                    url=event_url,
                ))
    return result


class DuelbitsSource:
    name = "duelbits"
    bookmaker = "Duelbits"
    host = "duelbits.com"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.duelbits_max_events
        self.poll_interval = max(1, settings.duelbits_poll_interval_seconds)
        self.stream_autostart = settings.duelbits_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._robots_checked = False

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get(f"{BASE_URL}/robots.txt")
        if response.status_code != 200:
            raise RuntimeError(f"Duelbits robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", PAGE_URL) or not parser.can_fetch("GoBetCollector", f"{API_BASE}/homepage/events?sportId=sr:sport:1"):
            raise RuntimeError("Duelbits robots.txt disallows sports collection")
        self._robots_checked = True

    async def _get_json(self, client: httpx.AsyncClient, path: str, params: dict, raw_endpoint: str):
        try:
            response = await client.get(f"{API_BASE}{path}", params=params)
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Duelbits returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Duelbits network error: {type(error).__name__}") from None
        if len(response.content) > 5_000_000:
            raise RuntimeError("Duelbits payload exceeds 5 MB")
        try:
            payload = response.json()
        except ValueError:
            raise RuntimeError("Duelbits returned invalid JSON") from None
        if self.raw_repository is not None:
            self.raw_repository.save_raw_snapshot(self.name, raw_endpoint, payload)
        return payload

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=40,
                follow_redirects=True,
                transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"},
            ) as client:
                await self._check_robots(client)
                homepage = await self._get_json(client, "/homepage/events", {
                    "sportId": "sr:sport:1", "time": "all", "limit": 3, "offset": 0,
                    "timezone": "UTC", "lang": "en", "state": "home",
                }, "homepage:soccer")
                events: dict[str, dict] = {}
                for category in homepage.get("data", []):
                    for tournament in category.get("tournaments", []):
                        for event in tournament.get("events", []):
                            if event.get("state") == "upcoming" and event.get("status") == "not_started" and int(event.get("marketCount") or 0) >= 5:
                                events.setdefault(str(event["id"]), event)
                            if len(events) >= self.max_events:
                                break
                        if len(events) >= self.max_events:
                            break
                    if len(events) >= self.max_events:
                        break
                factories = []
                for event in events.values():
                    def event_task(event=event):
                        async def fetch_event():
                            groups = await self._get_json(
                                client,
                                f"/events/{event['id']}/tabs/markets",
                                {"marketIds": MARKET_IDS, "lang": "en", "timezone": "UTC"},
                                f"event:{event['id']}:markets",
                            )
                            return event, groups
                        return fetch_event
                    factories.append(event_task())
                seen_boards: set[Board] = set()
                async for event, groups in as_completed_bounded(factories, 2):
                    board = Board(self.name, self.bookmaker, str(event["id"]))
                    seen_boards.add(board)
                    quotes = parse_duelbits_event(event, groups, datetime.now(UTC))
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

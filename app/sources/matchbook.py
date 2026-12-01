from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

API_BASE = "https://api.matchbook.com/edge/rest"
SPORT_SLUGS = {"15": "soccer", "9": "tennis", "110": "cricket", "120": "darts"}


class MatchbookSource:
    name = "matchbook"
    bookmaker = "Matchbook Exchange"
    host = "api.matchbook.com"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.sport_ids = settings.matchbook_sport_ids
        self.max_events = settings.matchbook_max_events
        self.poll_interval = max(1, settings.matchbook_poll_interval_seconds)
        self.stream_autostart = settings.matchbook_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()

    async def _get(self, client: httpx.AsyncClient, url: str):
        try:
            response = await client.get(url, headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"})
            response.raise_for_status()
            if len(response.content) > 5_000_000:
                raise RuntimeError("Matchbook payload exceeds 5 MB")
            payload = response.json()
            if self.raw_repository is not None:
                parsed = urlsplit(url)
                self.raw_repository.save_raw_snapshot(self.name, f"{parsed.scheme}://{parsed.netloc}{parsed.path}", payload)
            return payload
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Matchbook returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Matchbook network error: {type(error).__name__}") from None
        except ValueError:
            raise RuntimeError("Matchbook returned invalid JSON") from None

    @staticmethod
    def _line(name: str) -> Decimal | None:
        match = re.search(r"(-?\d+(?:\.\d+)?)\s*$", name)
        return Decimal(match.group(1)) if match else None

    @staticmethod
    def _handicap(name: str) -> Decimal | None:
        match = re.search(r"([+-]\d+(?:\.\d+)?)\s*$", name)
        return Decimal(match.group(1)) if match else None

    def parse_event(self, event: dict, received_at: datetime) -> list[Quote]:
        name_parts = event["name"].split(" vs ", 1)
        if len(name_parts) != 2:
            return []
        home, away = name_parts
        sport_id = str(event.get("sport-id", "15"))
        sport = SPORT_SLUGS.get(sport_id, sport_id)
        league = str(event.get("category-id", ["Matchbook"])[-2])
        result: list[Quote] = []
        for market in event.get("markets", []):
            if market.get("status") != "open":
                continue
            market_name = str(market.get("name", "")).casefold()
            runners = market.get("runners", [])
            runner_names = [str(runner.get("name", "")).casefold() for runner in runners]
            if market_name == "match odds":
                canonical = "moneyline_3way" if "draw" in runner_names or sport == "soccer" else "moneyline_2way"
            elif market_name == "total":
                canonical = "totals"
            elif market_name == "handicap":
                canonical = "asian_handicap"
            elif market_name == "double chance":
                canonical = "double_chance"
            elif market_name == "draw no bet":
                canonical = "draw_no_bet"
            elif market_name in {"half time/full time", "half time / full time", "halftime/fulltime"}:
                canonical = "ht_ft"
            elif market_name == "both teams to score":
                canonical = "btts"
            elif market_name == "home team total":
                canonical = "team_total_home"
            elif market_name == "away team total":
                canonical = "team_total_away"
            elif market_name == "odd/even":
                canonical = "odd_even"
            elif market_name == "first team to score":
                canonical = "first_team_to_score"
            elif market_name == "last team to score":
                canonical = "last_team_to_score"
            else:
                continue
            home_line = None
            if canonical == "asian_handicap":
                home_runner = next((runner for runner in runners if runner["name"] == home), None)
                home_line = self._handicap(home_runner["name"]) if home_runner else None
                if home_line is None:
                    continue
            for runner in runners:
                if runner.get("withdrawn") or runner.get("status") != "open":
                    continue
                price = next((item for item in runner.get("prices", []) if item.get("side") == "back"), None)
                if not price:
                    continue
                try:
                    odds = Decimal(str(price["decimal-odds"]))
                    if odds <= 1:
                        continue
                    runner_name = str(runner["name"])
                    normalized = runner_name.casefold()
                    if normalized == "draw":
                        outcome = "draw"
                    elif normalized == home.casefold():
                        outcome = "home"
                    elif normalized == away.casefold():
                        outcome = "away"
                    elif canonical in {"totals", "team_total_home", "team_total_away"}:
                        outcome = normalized.split(" ", 1)[0]
                    elif canonical == "asian_handicap":
                        outcome = "home" if normalized == home.casefold() else "away"
                    elif canonical == "double_chance":
                        parts = normalized.split(" or ")
                        mapped = {"home": "home", "away": "away", "draw": "draw"}
                        sides = {mapped.get(part, part) for part in parts}
                        outcome = {
                            frozenset({"home", "draw"}): "home_draw",
                            frozenset({"home", "away"}): "home_away",
                            frozenset({"draw", "away"}): "draw_away",
                        }.get(frozenset(sides))
                    elif canonical == "ht_ft":
                        parts = normalized.split("/")
                        if len(parts) != 2:
                            continue
                        mapped = {"home": "home", "away": "away", "draw": "draw"}
                        first = "home" if parts[0] == home.casefold() else "away" if parts[0] == away.casefold() else "draw"
                        second = "home" if parts[1] == home.casefold() else "away" if parts[1] == away.casefold() else "draw"
                        outcome = f"{first}_{second}"
                    elif canonical in {"first_team_to_score", "last_team_to_score"} and normalized == "no goal":
                        outcome = "none"
                    else:
                        outcome = normalized
                    if not outcome:
                        continue
                    line = self._line(runner_name) if canonical in {"totals", "team_total_home", "team_total_away"} else home_line
                    if canonical in {"totals", "team_total_home", "team_total_away"} and line is None:
                        continue
                    collected_at = received_at
                    if price.get("last-price-update-time"):
                        collected_at = datetime.fromisoformat(price["last-price-update-time"].replace("Z", "+00:00"))
                    result.append(Quote(
                        source=self.name,
                        bookmaker=self.bookmaker,
                        source_event_id=str(event["id"]),
                        sport=sport,
                        league=league,
                        home_team=home,
                        away_team=away,
                        starts_at=datetime.fromisoformat(event["start"].replace("Z", "+00:00")),
                        market=canonical,
                        outcome=outcome,
                        odds=odds,
                        line=line,
                        collected_at=collected_at,
                        url=f"https://www.matchbook.com/events/{event['id']}",
                    ))
                except (InvalidOperation, ValueError, KeyError):
                    continue
        return result

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(timeout=30, follow_redirects=True, transport=self.transport) as client:
                sports = ",".join(self.sport_ids)
                payload = await self._get(client, f"{API_BASE}/events?sport-ids={sports}&per-page={min(self.max_events, 100)}")
                seen_boards: set[Board] = set()
                received_at = datetime.now(UTC)
                for event in payload.get("events", [])[: self.max_events]:
                    if event.get("status") != "open":
                        continue
                    board = Board(self.name, self.bookmaker, str(event["id"]))
                    seen_boards.add(board)
                    quotes = self.parse_event(event, received_at)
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

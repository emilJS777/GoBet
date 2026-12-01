from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch
from .concurrency import as_completed_bounded
from .errors import RetryAfterError

API_BASE = "https://api.smarkets.com/v3"
SUPPORTED_TYPES = {
    "WINNER_3_WAY", "WINNER_2_WAY", "OVER_UNDER", "HANDICAP", "DOUBLE_CHANCE",
    "DRAW_NO_BET", "BTTS", "HALF_TIME_FULL_TIME", "FIRST_TEAM_TO_SCORE",
    "LAST_TEAM_TO_SCORE", "ODD_EVEN", "TEAM_TOTAL_HOME", "TEAM_TOTAL_AWAY",
}


def _canonical(market: dict) -> str | None:
    name = market.get("market_type", {}).get("name")
    return {
        "WINNER_3_WAY": "moneyline_3way",
        "WINNER_2_WAY": "moneyline_2way",
        "OVER_UNDER": "totals",
        "HANDICAP": "asian_handicap",
        "DOUBLE_CHANCE": "double_chance",
        "DRAW_NO_BET": "draw_no_bet",
        "BTTS": "btts",
        "HALF_TIME_FULL_TIME": "ht_ft",
        "FIRST_TEAM_TO_SCORE": "first_team_to_score",
        "LAST_TEAM_TO_SCORE": "last_team_to_score",
        "ODD_EVEN": "odd_even",
        "TEAM_TOTAL_HOME": "team_total_home",
        "TEAM_TOTAL_AWAY": "team_total_away",
    }.get(name)


def _outcome(contract: dict, canonical: str, home: str, away: str) -> str | None:
    slug = str(contract.get("slug", "")).casefold()
    name = str(contract.get("name", "")).casefold()
    if slug in {"home", "away", "draw", "over", "under", "yes", "no"}:
        return slug
    if canonical == "double_chance":
        return {"home-draw": "home_draw", "home-away": "home_away", "draw-away": "draw_away"}.get(slug)
    if canonical == "ht_ft":
        parts = re.split(r"[/\-]", slug)
        if len(parts) == 2:
            return f"{parts[0]}_{parts[1]}"
    if canonical in {"first_team_to_score", "last_team_to_score"} and slug in {"none", "no-goal"}:
        return "none"
    if name == home.casefold():
        return "home"
    if name == away.casefold():
        return "away"
    return None


def _teams_from_slug(slug: str) -> tuple[str, str]:
    fixture = slug.rsplit("/", 1)[-1]
    parts = fixture.split("-vs-", 1)
    if len(parts) != 2:
        return fixture, fixture
    return parts[0].replace("-", " ").title(), parts[1].replace("-", " ").title()


class SmarketsSource:
    name = "smarkets"
    bookmaker = "Smarkets Exchange"
    host = "api.smarkets.com"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.league_ids = settings.smarkets_league_ids
        self.max_events = settings.smarkets_max_events
        self.max_markets = settings.smarkets_max_markets_per_event
        self.poll_interval = max(1, settings.smarkets_poll_interval_seconds)
        self.stream_autostart = settings.smarkets_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()

    async def _get(self, client: httpx.AsyncClient, url: str):
        try:
            response = await client.get(url, headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"})
            response.raise_for_status()
            if len(response.content) > 5_000_000:
                raise RuntimeError("Smarkets payload exceeds 5 MB")
            payload = response.json()
            if self.raw_repository is not None:
                parsed = urlsplit(url)
                self.raw_repository.save_raw_snapshot(self.name, f"{parsed.scheme}://{parsed.netloc}{parsed.path}", payload)
            return payload
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 429:
                retry_after = int(error.response.headers.get("retry-after", "120"))
                raise RetryAfterError(retry_after) from None
            raise RuntimeError(f"Smarkets returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Smarkets network error: {type(error).__name__}") from None
        except ValueError:
            raise RuntimeError("Smarkets returned invalid JSON") from None

    async def _market_quotes(self, client: httpx.AsyncClient, event: dict, market: dict, received_at: datetime) -> list[Quote]:
        canonical = _canonical(market)
        if not canonical:
            return []
        home, away = _teams_from_slug(event["full_slug"])
        contracts_response, quotes_response = await asyncio.gather(
            self._get(client, f"{API_BASE}/markets/{market['id']}/contracts/"),
            self._get(client, f"{API_BASE}/markets/{market['id']}/quotes/"),
        )
        contracts = {str(contract["id"]): contract for contract in contracts_response.get("contracts", [])}
        result: list[Quote] = []
        for contract_id, quote in quotes_response.items():
            contract = contracts.get(str(contract_id))
            if not contract:
                continue
            bids = quote.get("bids") or []
            if not bids:
                continue
            try:
                price = Decimal(str(bids[0]["price"]))
                if price <= 0:
                    continue
                odds = Decimal(10000) / price
                if odds <= 1:
                    continue
                outcome = _outcome(contract, canonical, home, away)
                if not outcome:
                    continue
                line_value = market.get("market_type", {}).get("param")
                line = Decimal(str(line_value)) if line_value is not None else None
                if canonical in {"totals", "team_total_home", "team_total_away"} and line is None:
                    continue
                result.append(Quote(
                    source=self.name,
                    bookmaker=self.bookmaker,
                    source_event_id=str(event["id"]),
                    sport="soccer",
                    league=event["full_slug"].split("/")[3].replace("-", " ").title(),
                    home_team=home,
                    away_team=away,
                    starts_at=datetime.fromisoformat(event["start_datetime"].replace("Z", "+00:00")),
                    market=canonical,
                    outcome=outcome,
                    odds=odds,
                    line=line,
                    collected_at=received_at,
                    url="https://smarkets.com" + event["full_slug"],
                ))
            except (InvalidOperation, ValueError, KeyError):
                continue
        return result

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(timeout=30, follow_redirects=True, transport=self.transport) as client:
                seen_boards: set[Board] = set()
                for league_id in self.league_ids:
                    payload = await self._get(client, f"{API_BASE}/events/?parent_id={league_id}&state=upcoming")
                    events = payload.get("events", [])[: self.max_events]
                    factories = []
                    for event in events:
                        event_id = str(event["id"])
                        board = Board(self.name, self.bookmaker, event_id)
                        seen_boards.add(board)

                        def event_task(event=event):
                            async def fetch_markets():
                                return event, await self._get(client, f"{API_BASE}/events/{event['id']}/markets/")
                            return fetch_markets

                        factories.append(event_task())
                    async for event, markets_payload in as_completed_bounded(factories, 1):
                        received_at = datetime.now(UTC)
                        markets = [market for market in markets_payload.get("markets", []) if market.get("state") == "open" and market.get("market_type", {}).get("name") in SUPPORTED_TYPES]
                        markets = markets[: self.max_markets]
                        market_factories = []
                        for market in markets:
                            def market_task(market=market):
                                async def fetch_quotes():
                                    return market, await self._market_quotes(client, event, market, received_at)
                                return fetch_quotes
                            market_factories.append(market_task())
                        event_quotes = []
                        async for market, quotes in as_completed_bounded(market_factories, 1):
                            event_quotes.extend(quotes)
                        board = Board(self.name, self.bookmaker, str(event["id"]))
                        yield QuoteBatch(tuple(event_quotes), replace_boards=True, clear_boards=() if event_quotes else (board,))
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

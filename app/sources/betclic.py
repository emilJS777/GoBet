from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://www.betclic.fr"
PAGE_URL = f"{BASE_URL}/"


def _price(value: str) -> Decimal | None:
    try:
        price = Decimal(value.strip().replace("\u00a0", "").replace(",", "."))
    except InvalidOperation:
        return None
    return price if Decimal("1") < price <= Decimal("1000") else None


def _start(date_text: str, hour_text: str, now: datetime) -> datetime | None:
    # Betclic production SSR displays UTC kickoff hours, verified against
    # Cloudbet/Betsson for the same matches. Other calendar forms are skipped.
    normalized = " ".join(date_text.casefold().split())
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", hour_text.strip())
    if not match:
        return None
    if "aujourd" in normalized:
        days = 0
    elif "demain" in normalized:
        days = 1
    else:
        return None
    day = now.astimezone(UTC).date() + timedelta(days=days)
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


def parse_betclic_html(html: str, received_at: datetime, max_events: int = 20) -> list[Quote]:
    soup = BeautifulSoup(html, "html.parser")
    quotes: list[Quote] = []
    seen_events: set[str] = set()
    for card in soup.select("a.cardEvent[href]"):
        if len(seen_events) >= max_events:
            break
        try:
            event_node = card.select_one('[data-qa="event-card"][data-match-id]')
            event_id = event_node["data-match-id"] if event_node else re.search(r"-m(\d+)(?:$|[/?#])", card["href"]).group(1)
            home_node = card.select_one('[data-qa="contestant-1-label"]')
            away_node = card.select_one('[data-qa="contestant-2-label"]')
            date_node = card.select_one('[data-qa="scoreboard-date"]')
            hour_node = card.select_one('[data-qa="scoreboard-hour"]')
            if not all((home_node, away_node, date_node, hour_node)) or event_id in seen_events:
                continue
            starts_at = _start(date_node.get_text(" ", strip=True), hour_node.get_text(" ", strip=True), received_at)
            if starts_at is None:
                continue
            buttons = card.select('button[data-qa="market-selection"]')
            if len(buttons) != 3:
                continue
            labels = [button.select_one('[data-qa="odds-label"]') for button in buttons]
            prices = [_price(button.select_one('[data-qa="odds-value"]').get_text(" ", strip=True)) for button in buttons]
            if labels[1] is None or "nul" not in labels[1].get_text(" ", strip=True).casefold() or any(price is None for price in prices):
                continue
            league_node = card.select_one('[data-qa="event-info-competition-name"]')
            league = league_node.get_text(" ", strip=True) if league_node else "Football"
            seen_events.add(event_id)
            for outcome, price in zip(("home", "draw", "away"), prices):
                quotes.append(Quote(
                    source="betclic",
                    bookmaker="Betclic",
                    source_event_id=event_id,
                    sport="soccer",
                    league=league,
                    home_team=home_node.get_text(" ", strip=True),
                    away_team=away_node.get_text(" ", strip=True),
                    starts_at=starts_at,
                    market="moneyline_3way",
                    outcome=outcome,
                    odds=price,
                    period="full_time",
                    collected_at=received_at,
                    url=urljoin(BASE_URL, card["href"]),
                ))
        except (KeyError, AttributeError, TypeError, ValueError):
            continue
    return quotes


class BetclicSource:
    name = "betclic"
    bookmaker = "Betclic"
    host = "www.betclic.fr"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.betclic_max_events
        self.poll_interval = max(1, settings.betclic_poll_interval_seconds)
        self.stream_autostart = settings.betclic_stream_enabled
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
            raise RuntimeError(f"Betclic robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", PAGE_URL):
            raise RuntimeError("Betclic robots.txt disallows the SSR sports page")
        self._robots_checked = True

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=40,
                follow_redirects=True,
                transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "text/html"},
            ) as client:
                await self._check_robots(client)
                try:
                    response = await client.get(PAGE_URL)
                    response.raise_for_status()
                except httpx.HTTPStatusError as error:
                    raise RuntimeError(f"Betclic returned HTTP {error.response.status_code}") from None
                except httpx.RequestError as error:
                    raise RuntimeError(f"Betclic network error: {type(error).__name__}") from None
                if len(response.content) > 5_000_000:
                    raise RuntimeError("Betclic HTML exceeds 5 MB")
                html = response.text
                if self.raw_repository is not None:
                    self.raw_repository.save_raw_snapshot(self.name, "home:ssr", {"content_type": "text/html", "html": html})
            received_at = datetime.now(UTC)
            quotes = parse_betclic_html(html, received_at, self.max_events)
            grouped: dict[str, list[Quote]] = {}
            for quote in quotes:
                grouped.setdefault(quote.source_event_id, []).append(quote)
            seen_boards = {Board(self.name, self.bookmaker, event_id) for event_id in grouped}
            for items in grouped.values():
                yield QuoteBatch(tuple(items), replace_boards=True)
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

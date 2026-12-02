from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from ..config import Settings
from ..models import Board, Quote, QuoteBatch
from .concurrency import as_completed_bounded

BASE_URL = "https://www.betclic.fr"
PAGE_URL = f"{BASE_URL}/"
JSON_DECODER = json.JSONDecoder()


def _price(value) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal("1") < price <= Decimal("1000") else None


def discover_betclic_events(html: str, max_events: int = 20) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    events: list[dict] = []
    seen: set[str] = set()
    for card in soup.select("a.cardEvent[href]"):
        if len(events) >= max_events:
            break
        try:
            event_node = card.select_one('[data-qa="event-card"][data-match-id]')
            event_id = event_node["data-match-id"] if event_node else re.search(r"-m(\d+)(?:$|[/?#])", card["href"]).group(1)
            home_node = card.select_one('[data-qa="contestant-1-label"]')
            away_node = card.select_one('[data-qa="contestant-2-label"]')
            if not home_node or not away_node or event_id in seen:
                continue
            league_node = card.select_one('[data-qa="event-info-competition-name"]')
            seen.add(event_id)
            events.append({
                "id": event_id,
                "home": home_node.get_text(" ", strip=True),
                "away": away_node.get_text(" ", strip=True),
                "league": league_node.get_text(" ", strip=True) if league_node else "Football",
                "url": urljoin(BASE_URL, card["href"]),
            })
        except (KeyError, AttributeError, TypeError, ValueError):
            continue
    return events


def parse_betclic_event_page(html: str, event: dict, received_at: datetime) -> list[Quote]:
    date_match = re.search(r'"matchDateUtc":"([^"]+)"', html)
    if not date_match:
        return []
    try:
        starts_at = datetime.fromisoformat(date_match.group(1).replace("Z", "+00:00"))
    except ValueError:
        return []
    for match in re.finditer(r'"mainSelections":', html):
        start = match.end()
        try:
            selections, _ = JSON_DECODER.raw_decode(html, start)
        except (ValueError, TypeError):
            continue
        if not isinstance(selections, list) or len(selections) != 3:
            continue
        outcomes: dict[str, Decimal] = {}
        for selection in selections:
            if not isinstance(selection, dict) or selection.get("isLive") is not False or selection.get("status") != 1:
                outcomes = {}
                break
            name = str(selection.get("name", "")).casefold()
            if name == event["home"].casefold():
                outcome = "home"
            elif name == event["away"].casefold():
                outcome = "away"
            elif name == "nul":
                outcome = "draw"
            else:
                outcomes = {}
                break
            price = _price(selection.get("odds"))
            if price is None:
                outcomes = {}
                break
            outcomes[outcome] = price
        if set(outcomes) != {"home", "draw", "away"}:
            continue
        return [Quote(
            source="betclic",
            bookmaker="Betclic",
            source_event_id=event["id"],
            sport="soccer",
            league=event["league"],
            home_team=event["home"],
            away_team=event["away"],
            starts_at=starts_at,
            market="moneyline_3way",
            outcome=outcome,
            odds=price,
            period="full_time",
            collected_at=received_at,
            url=event["url"],
        ) for outcome, price in outcomes.items()]
    return []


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

    async def _get_html(self, client: httpx.AsyncClient, url: str, raw_endpoint: str) -> str:
        try:
            response = await client.get(url)
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Betclic returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Betclic network error: {type(error).__name__}") from None
        if len(response.content) > 5_000_000:
            raise RuntimeError("Betclic HTML exceeds 5 MB")
        html = response.text
        if self.raw_repository is not None:
            self.raw_repository.save_raw_snapshot(self.name, raw_endpoint, {"content_type": "text/html", "html": html})
        return html

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=40,
                follow_redirects=True,
                transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "text/html"},
            ) as client:
                await self._check_robots(client)
                homepage = await self._get_html(client, PAGE_URL, "home:ssr")
                events = discover_betclic_events(homepage, self.max_events)
                factories = []
                for event in events:
                    def event_task(event=event):
                        async def fetch_event():
                            return event, await self._get_html(client, event["url"], f"event:{event['id']}")
                        return fetch_event
                    factories.append(event_task())
                seen_boards: set[Board] = set()
                async for event, html in as_completed_bounded(factories, 2):
                    board = Board(self.name, self.bookmaker, event["id"])
                    seen_boards.add(board)
                    quotes = parse_betclic_event_page(html, event, datetime.now(UTC))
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

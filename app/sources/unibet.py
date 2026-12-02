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

BASE_URL = "https://www.unibet.fr"
PAGE_URL = f"{BASE_URL}/paris-tous-sports"
ROBOTS_URL = f"{BASE_URL}/robots.txt"


def _price(value) -> Decimal | None:
    try:
        price = Decimal(str(value).replace(",", "."))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def discover_unibet_events(html: str, max_events: int = 10) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    events: list[dict] = []
    seen: set[str] = set()
    for card in soup.select("a.psel-event__link[href]"):
        href = card["href"]
        if not href.startswith("/paris-football/") or "/cotes-boostees/" in href:
            continue
        match = re.search(r"/(\d+)(?:/|$)", href)
        names = [node.get_text(" ", strip=True) for node in card.select(".psel-opponent__name")]
        league_node = card.select_one(".psel-event-info__competition")
        if match is None or len(names) != 2 or match.group(1) in seen:
            continue
        event_id = match.group(1)
        seen.add(event_id)
        events.append({
            "id": event_id, "home": names[0], "away": names[1],
            "league": league_node.get_text(" ", strip=True) if league_node else "Football",
            "url": urljoin(BASE_URL, href),
        })
        if len(events) >= max_events:
            break
    return events


def parse_unibet_event_page(html: str, event: dict, received_at: datetime) -> list[Quote]:
    soup = BeautifulSoup(html, "html.parser")
    node = soup.find("script", id="serverApp-state")
    if node is None or not node.string:
        return []
    try:
        payload = json.loads(node.string)
        events = payload["EventsDetail"]["events"]
        data = next(item for item in events if str(item.get("id")) == event["id"] and item.get("eventKind") == "MAIN")
        if data.get("sportCode") != "FOOT":
            return []
        starts_at = datetime.fromisoformat(str(data["parsedStart"]).replace("Z", "+00:00"))
        home = str(data["opponentA"]["label"])
        away = str(data["opponentB"]["label"])
        league = str(data["path"]["league"]["label"])
    except (ValueError, KeyError, TypeError, StopIteration):
        return []
    if home != event["home"] or away != event["away"] or starts_at <= received_at:
        return []
    for group in data.get("groupedMarkets", []):
        for market in group.get("markets", []):
            if (
                market.get("style") != "WIN_DRAW_WIN" or market.get("marketTypeId") != 1
                or market.get("periodId") != 100 or market.get("period") != "90 Mins"
                or market.get("suspended") is not False or len(market.get("outcomes", [])) != 3
            ):
                continue
            prices: dict[str, Decimal] = {}
            for outcome in market["outcomes"]:
                if (
                    outcome.get("eventId") != data.get("id") or outcome.get("hidden") is not False
                    or outcome.get("suspended") is not False
                ):
                    prices = {}
                    break
                label = str(outcome.get("description") or "")
                code = "draw" if label == "N" else "home" if label == home else "away" if label == away else None
                price = _price(outcome.get("price"))
                if code is None or code in prices or price is None:
                    prices = {}
                    break
                prices[code] = price
            if set(prices) != {"home", "draw", "away"}:
                continue
            return [Quote(
                source="unibet", bookmaker="Unibet", source_event_id=event["id"],
                sport="soccer", league=league, home_team=home, away_team=away,
                starts_at=starts_at, market="moneyline_3way", outcome=outcome, odds=odds,
                period="full_time", collected_at=received_at, url=event["url"],
            ) for outcome, odds in prices.items()]
    return []


class UnibetSource:
    name = "unibet"
    bookmaker = "Unibet"
    host = "www.unibet.fr"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.unibet_max_events
        self.poll_interval = max(1, settings.unibet_poll_interval_seconds)
        self.stream_autostart = settings.unibet_stream_enabled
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
            raise RuntimeError(f"Unibet robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", PAGE_URL) or not parser.can_fetch("GoBetCollector", f"{BASE_URL}/paris-football/"):
            raise RuntimeError("Unibet robots.txt disallows permitted SSR collection")
        self._robots_checked = True

    async def _get_html(self, client: httpx.AsyncClient, url: str, raw_endpoint: str) -> str:
        try:
            response = await client.get(url)
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Unibet returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Unibet network error: {type(error).__name__}") from None
        if len(response.content) > 8_000_000:
            raise RuntimeError("Unibet HTML exceeds 8 MB")
        html = response.text
        if self.raw_repository is not None:
            self.raw_repository.save_raw_snapshot(self.name, raw_endpoint, {"content_type": "text/html", "html": html})
        return html

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=50, follow_redirects=True, transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "text/html"},
            ) as client:
                await self._check_robots(client)
                homepage = await self._get_html(client, PAGE_URL, "home:ssr")
                events = discover_unibet_events(homepage, self.max_events)
                factories = []
                for event in events:
                    def event_task(event=event):
                        async def fetch_event():
                            return event, await self._get_html(client, event["url"], f"event:{event['id']}:ssr")
                        return fetch_event
                    factories.append(event_task())
                seen_boards: set[Board] = set()
                async for event, html in as_completed_bounded(factories, 2):
                    board = Board(self.name, self.bookmaker, event["id"])
                    seen_boards.add(board)
                    quotes = parse_unibet_event_page(html, event, datetime.now(UTC))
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

from __future__ import annotations

import asyncio
import re
import unicodedata
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://www.bwin.fr"
PAGE_URL = f"{BASE_URL}/fr/sports"
API_URL = f"{PAGE_URL}/api/widget/widgetdata"
WIDGET_ID = "/mobilesports-v1.0/layout/layout_standards/modules/upcominggrid"


def _slug(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.casefold()).strip("-")


def _price(value) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def bwin_event_url(fixture: dict) -> str | None:
    try:
        event_id = str(fixture["id"])
        slug = _slug(str(fixture["name"]["value"]))
    except (KeyError, TypeError):
        return None
    if not re.fullmatch(r"\d+:\d+", event_id) or not slug:
        return None
    return f"{BASE_URL}/fr/sports/tournois/{slug}-{event_id}"


def parse_bwin_fixture(fixture: dict, received_at: datetime) -> list[Quote]:
    try:
        if fixture.get("isOpenForBetting") is not True or fixture.get("fixtureType") != "PairGame":
            return []
        starts_at = datetime.fromisoformat(str(fixture["startDate"]).replace("Z", "+00:00"))
        sport = str(fixture["sport"]["name"]["value"])
        league = str(fixture["competition"]["name"]["value"])
        participants = fixture["participants"]
        home = str(next(item for item in participants if item.get("properties", {}).get("type") == "HomeTeam")["name"]["value"])
        away = str(next(item for item in participants if item.get("properties", {}).get("type") == "AwayTeam")["name"]["value"])
    except (KeyError, TypeError, ValueError, StopIteration):
        return []
    if sport.casefold() not in {"football", "soccer"} or not home or not away or starts_at <= received_at:
        return []
    event_url = bwin_event_url(fixture)
    if event_url is None:
        return []
    for market in fixture.get("optionMarkets", []):
        parameters = {item.get("key"): item.get("value") for item in market.get("parameters", [])}
        if parameters.get("MarketType") != "3way" or parameters.get("Period") != "RegularTime" or market.get("isMain") is not True:
            continue
        prices: dict[str, Decimal] = {}
        for option in market.get("options", []):
            if option.get("status") != "Visible":
                continue
            option_types = option.get("parameters", {}).get("optionTypes", [])
            code = "draw" if "Draw" in option_types else {"1": "home", "X": "draw", "2": "away"}.get(str(option.get("sourceName", {}).get("value")))
            price = _price(option.get("price", {}).get("odds"))
            if code is None or price is None or code in prices:
                return []
            prices[code] = price
        if set(prices) != {"home", "draw", "away"}:
            continue
        return [Quote(
            source="bwin", bookmaker="Bwin", source_event_id=str(fixture["id"]),
            sport="soccer", league=league, home_team=home, away_team=away,
            starts_at=starts_at, market="moneyline_3way", outcome=outcome, odds=odds,
            period="full_time", collected_at=received_at, url=event_url,
        ) for outcome, odds in prices.items()]
    return []


class BwinSource:
    name = "bwin"
    bookmaker = "Bwin"
    host = "www.bwin.fr"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.bwin_max_events
        self.poll_interval = max(1, settings.bwin_poll_interval_seconds)
        self.stream_autostart = settings.bwin_stream_enabled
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
            raise RuntimeError(f"Bwin robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", PAGE_URL) or not parser.can_fetch("GoBetCollector", API_URL):
            raise RuntimeError("Bwin robots.txt disallows sports collection")
        self._robots_checked = True

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=45, follow_redirects=True, transport=self.transport,
                headers={
                    "User-Agent": "GoBetCollector/1.0", "Accept": "application/json, text/plain, */*",
                    "Referer": PAGE_URL, "x-bwin-browser-url": PAGE_URL, "x-bwin-sports-api": "prod",
                    "sports-api-version": "SportsAPIv2", "x-app-context": "default",
                    "x-from-product": "undefined", "x-device-type": "desktop_Linux",
                },
            ) as client:
                await self._check_robots(client)
                try:
                    response = await client.get(API_URL, params={
                        "layoutSize": "Large", "page": "HomeLobby", "widgetId": WIDGET_ID,
                        "shouldIncludePayload": "true",
                    })
                    response.raise_for_status()
                except httpx.HTTPStatusError as error:
                    raise RuntimeError(f"Bwin returned HTTP {error.response.status_code}") from None
                except httpx.RequestError as error:
                    raise RuntimeError(f"Bwin network error: {type(error).__name__}") from None
                if len(response.content) > 5_000_000:
                    raise RuntimeError("Bwin payload exceeds 5 MB")
                try:
                    payload = response.json()
                    widgets = payload["widgets"]
                    if not isinstance(widgets, list):
                        raise TypeError
                    widget = next(item for item in widgets if item.get("id") == WIDGET_ID)
                    fixtures = widget["payload"]["fixtures"]
                    if not isinstance(fixtures, list):
                        raise TypeError
                except (ValueError, KeyError, TypeError, StopIteration):
                    raise RuntimeError("Bwin returned an invalid widget response") from None
                if self.raw_repository is not None:
                    self.raw_repository.save_raw_snapshot(self.name, "widget:upcominggrid", payload)
            received_at = datetime.now(UTC)
            seen_boards: set[Board] = set()
            for fixture in fixtures[: self.max_events]:
                board = Board(self.name, self.bookmaker, str(fixture.get("id")))
                seen_boards.add(board)
                quotes = parse_bwin_fixture(fixture, received_at)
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

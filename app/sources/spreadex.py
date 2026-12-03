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

BASE_URL = "https://www.spreadex.com"
MODEL_URL = f"{BASE_URL}/sports/model/api/SubscribeModel"
PAGE_URL = f"{BASE_URL}/sports/en-GB/spread-betting"
PANEL_REF = "m1.s.d.coupon.panel:10047"
ITEMS_REF = "m1.s.d.coupon.panel.items.fo:10047/66"


def _slug(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.casefold()).strip("-")


def _price(selection: dict) -> Decimal | None:
    try:
        numerator = Decimal(str(selection["numerator"]))
        denominator = Decimal(str(selection["denominator"]))
        price = Decimal(1) + numerator / denominator
    except (InvalidOperation, KeyError, TypeError, ZeroDivisionError):
        return None
    return price if Decimal("1") < price <= Decimal("1000") else None


def spreadex_event_url(item: dict, league: str, base_url: str = BASE_URL) -> str | None:
    try:
        page_id = int(item["pricingPageId"])
        event_slug = _slug(item["name"])
        league_slug = _slug(league)
    except (KeyError, TypeError, ValueError):
        return None
    if not event_slug or not league_slug:
        return None
    return f"{base_url}/sports/en-GB/spread-betting/football/{league_slug}/{event_slug}/fo/p{page_id}"


def parse_spreadex_event(
    item: dict, selections: list[dict], league: str, received_at: datetime,
    source_name: str = "spreadex", bookmaker: str = "Spreadex", base_url: str = BASE_URL,
) -> list[Quote]:
    try:
        if item.get("isHidden") or item.get("isGreyed") or item.get("fixedOddsStatus") != 1 or item.get("inPlayStatus") != "S":
            return []
        start = datetime.fromtimestamp(int(item["eventStartTimeMs"]) / 1000, UTC)
        if start <= received_at:
            return []
        home_name = str(item["teamKit"]["team1Name"])
        away_name = str(item["teamKit"]["team2Name"])
        page_id = str(item["pricingPageId"])
    except (KeyError, TypeError, ValueError):
        return []
    outcomes: dict[str, Decimal] = {}
    for selection in selections:
        market = selection.get("market") or {}
        if (
            market.get("marketName") != "Match Result"
            or market.get("allowSpBets") is not False
            or market.get("onlySpBets") is not False
            or selection.get("isLinebet") is not False
            or selection.get("status") != 210002
            or selection.get("viewableOnline") != 1
        ):
            return []
        team = selection.get("team")
        if team is None:
            outcome = "draw"
        elif str(team).casefold() == home_name.casefold():
            outcome = "home"
        elif str(team).casefold() == away_name.casefold():
            outcome = "away"
        else:
            return []
        price = _price(selection)
        if price is None:
            return []
        outcomes[outcome] = price
    if set(outcomes) != {"home", "draw", "away"}:
        return []
    event_url = spreadex_event_url(item, league, base_url)
    return [Quote(
        source=source_name,
        bookmaker=bookmaker,
        source_event_id=page_id,
        sport="soccer",
        league=league,
        home_team=home_name,
        away_team=away_name,
        starts_at=start,
        market="moneyline_3way",
        outcome=outcome,
        odds=price,
        period="full_time",
        collected_at=received_at,
        url=event_url,
    ) for outcome, price in outcomes.items()]


class SpreadexSource:
    name = "spreadex"
    bookmaker = "Spreadex"
    host = "www.spreadex.com"
    is_demo = False
    snapshot_mode = "delta"

    base_url = BASE_URL
    page_url = PAGE_URL
    panel_ref = PANEL_REF
    items_ref = ITEMS_REF

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        prefix = getattr(self, "settings_prefix", self.name.replace("-", "_"))
        self.max_events = getattr(settings, f"{prefix}_max_events")
        self.poll_interval = max(1, getattr(settings, f"{prefix}_poll_interval_seconds"))
        self.stream_autostart = getattr(settings, f"{prefix}_stream_enabled")
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._robots_checked = False

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get(f"{self.base_url}/robots.txt")
        if response.status_code != 200:
            raise RuntimeError(f"Spreadex robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", self.page_url) or not parser.can_fetch("GoBetCollector", f"{self.base_url}/sports/model/api/SubscribeModel?modelRef={self.panel_ref}"):
            raise RuntimeError("Spreadex robots.txt disallows sports model collection")
        self._robots_checked = True

    async def _get_model(self, client: httpx.AsyncClient, reference: str, raw_endpoint: str) -> dict:
        try:
            response = await client.get(f"{self.base_url}/sports/model/api/SubscribeModel", params={"modelRef": reference})
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Spreadex returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Spreadex network error: {type(error).__name__}") from None
        if len(response.content) > 5_000_000:
            raise RuntimeError("Spreadex payload exceeds 5 MB")
        try:
            payload = response.json()
            model = payload["model"]
        except (ValueError, KeyError, TypeError):
            raise RuntimeError("Spreadex returned an invalid model") from None
        if self.raw_repository is not None:
            self.raw_repository.save_raw_snapshot(self.name, raw_endpoint, payload)
        return model

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=40,
                follow_redirects=True,
                transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"},
            ) as client:
                await self._check_robots(client)
                panel, items = await asyncio.gather(
                    self._get_model(client, self.panel_ref, "panel:premier-league"),
                    self._get_model(client, self.items_ref, "panel-items:match-result"),
                )
            league = str(panel.get("name") or "Premier League")
            selections_by_menu: dict[str, list[dict]] = {}
            for selection in items.get("couponItems", []):
                selections_by_menu.setdefault(str(selection["menuId"]), []).append(selection["selection"])
            received_at = datetime.now(UTC)
            seen_boards: set[Board] = set()
            for item in panel.get("panelItems", [])[: self.max_events]:
                board = Board(self.name, self.bookmaker, str(item.get("pricingPageId")))
                seen_boards.add(board)
                quotes = parse_spreadex_event(
                    item, selections_by_menu.get(str(item.get("menuId")), []), league, received_at,
                    source_name=self.name, bookmaker=self.bookmaker, base_url=self.base_url,
                )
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



class SportingIndexSource(SpreadexSource):
    name = "sporting-index"
    bookmaker = "Sporting Index"
    host = "www.sportingindex.com"
    base_url = "https://www.sportingindex.com"

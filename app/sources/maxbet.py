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

BASE_URL = "https://www.maxbet.rs"
API_URL = f"{BASE_URL}/restapi/offer/en/top/mob"
CATEGORIES_URL = f"{BASE_URL}/restapi/offer/en/categories/top/gl"
LEAGUE_URL = f"{BASE_URL}/restapi/offer/en/sport/S/league"
ROBOTS_URL = f"{BASE_URL}/robots.txt"
PAGE_URL = f"{BASE_URL}/en/sport-betting/football"


def _slug(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.casefold()).strip("-")


def _price(value) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def maxbet_event_url(item: dict) -> str | None:
    try:
        event_id = int(item["id"])
        league_id = int(item["leagueId"])
        league_slug = _slug(str(item["leagueName"]))
        event_slug = f"{_slug(str(item['home']))}-v-{_slug(str(item['away']))}"
    except (KeyError, TypeError, ValueError):
        return None
    if not league_slug or not event_slug:
        return None
    return f"{BASE_URL}/en/sport-betting/football/S/{league_slug}/{league_id}/special/{event_slug}/{event_id}"


def parse_maxbet_event(item: dict, received_at: datetime) -> list[Quote]:
    try:
        if item.get("sport") != "S" or item.get("status") != 0 or item.get("blocked") is not False:
            return []
        event_id = str(item["id"])
        home = str(item["home"])
        away = str(item["away"])
        league = str(item["leagueName"])
        starts_at = datetime.fromtimestamp(int(item["kickOffTime"]) / 1000, UTC)
        odds_data = item["odds"]
    except (KeyError, TypeError, ValueError, OverflowError):
        return []
    if not home or not away or not league or starts_at <= received_at:
        return []
    prices = {outcome: _price(odds_data.get(key)) for outcome, key in (("home", "1"), ("draw", "2"), ("away", "3"))}
    if any(price is None for price in prices.values()):
        return []
    event_url = maxbet_event_url(item)
    if event_url is None:
        return []
    return [Quote(
        source="maxbet", bookmaker="Maxbet", source_event_id=event_id,
        sport="soccer", league=league, home_team=home, away_team=away,
        starts_at=starts_at, market="moneyline_3way", outcome=outcome, odds=odds,
        period="full_time", collected_at=received_at, url=event_url,
    ) for outcome, odds in prices.items() if odds is not None]


class MaxbetSource:
    name = "maxbet"
    bookmaker = "Maxbet"
    host = "www.maxbet.rs"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.maxbet_max_events
        self.poll_interval = max(1, settings.maxbet_poll_interval_seconds)
        self.stream_autostart = settings.maxbet_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._robots_checked = False

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get(ROBOTS_URL)
        if response.status_code == 404:
            self._robots_checked = True
            return
        if response.status_code != 200:
            raise RuntimeError(f"Maxbet robots.txt unavailable: HTTP {response.status_code}")
        if "user-agent:" not in response.text.casefold():
            # The Angular SPA currently answers /robots.txt with its index.html;
            # that is a missing robots file, not an allow/disallow directive.
            if "text/html" not in response.headers.get("content-type", ""):
                raise RuntimeError("Maxbet returned an invalid robots.txt")
            self._robots_checked = True
            return
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not all(parser.can_fetch("GoBetCollector", url) for url in (API_URL, CATEGORIES_URL, PAGE_URL)):
            raise RuntimeError("Maxbet robots.txt disallows offer collection")
        self._robots_checked = True

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=45, follow_redirects=True, transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"},
            ) as client:
                await self._check_robots(client)

                async def get_json(url: str, raw_endpoint: str) -> dict:
                    try:
                        params = {"annex": 3, "mobileVersion": "1.21.27", "locale": "en"}
                        if url == CATEGORIES_URL:
                            params.update({"tag": "Top_lige", "leaguesLimit": 10})
                        response = await client.get(url, params=params)
                        response.raise_for_status()
                    except httpx.HTTPStatusError as error:
                        raise RuntimeError(f"Maxbet returned HTTP {error.response.status_code}") from None
                    except httpx.RequestError as error:
                        raise RuntimeError(f"Maxbet network error: {type(error).__name__}") from None
                    if len(response.content) > 5_000_000:
                        raise RuntimeError("Maxbet payload exceeds 5 MB")
                    try:
                        payload = response.json()
                    except ValueError:
                        raise RuntimeError("Maxbet returned invalid JSON") from None
                    if self.raw_repository is not None:
                        self.raw_repository.save_raw_snapshot(self.name, raw_endpoint, payload)
                    return payload

                categories_payload = await get_json(CATEGORIES_URL, "categories:top")
                categories = categories_payload.get("categories")
                if not isinstance(categories, list):
                    raise RuntimeError("Maxbet returned an invalid category response")
                league_ids: list[str] = []
                for group in categories:
                    for league in group.get("children") or []:
                        if (
                            league.get("type") == "LEAGUE" and league.get("sport") == "S"
                            and str(league.get("id", "")).isdigit() and int(league.get("count") or 0) > 0
                            and str(league["id"]) not in league_ids
                        ):
                            league_ids.append(str(league["id"]))
                events: list[dict] = []
                for league_id in league_ids[:8]:
                    payload = await get_json(f"{LEAGUE_URL}/{league_id}/mob", f"league:{league_id}")
                    league_events = payload.get("esMatches")
                    if not isinstance(league_events, list):
                        raise RuntimeError("Maxbet returned an invalid league offer response")
                    events.extend(item for item in league_events if isinstance(item, dict))
            received_at = datetime.now(UTC)
            candidates_by_id = {
                str(item["id"]): item
                for item in events
                if item.get("sport") == "S" and item.get("id") is not None
            }
            candidates = sorted(candidates_by_id.values(), key=lambda item: int(item.get("kickOffTime") or 0))
            seen_boards: set[Board] = set()
            for item in candidates[: self.max_events]:
                board = Board(self.name, self.bookmaker, str(item["id"]))
                seen_boards.add(board)
                quotes = parse_maxbet_event(item, received_at)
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

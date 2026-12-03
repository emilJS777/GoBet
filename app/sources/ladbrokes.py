from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://www.ladbrokes.be"
PAGE_URL = f"{BASE_URL}/en/sports.switched/"
API_URL = f"{BASE_URL}/prematch-homepage-service/sport-schedule/services/prematch-homepage/next"


def _price(value) -> Decimal | None:
    try:
        price = Decimal(str(value)) / Decimal(100)
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def ladbrokes_event_url(tab: dict, event_info: dict) -> str | None:
    base = tab.get("breadCrumbInfo", {}).get("fullUrl")
    alias = event_info.get("aliasUrl")
    if not isinstance(base, str) or (base != "/calcio" and not base.startswith("/calcio/")) or not isinstance(alias, str) or not alias:
        return None
    return f"{BASE_URL}/en/sports/#!{base}/{alias}"


def parse_ladbrokes_event(tab: dict, event: dict, received_at: datetime) -> list[Quote]:
    info = event.get("eventInfo", {})
    try:
        if info.get("live") is not False:
            return []
        starts_at = datetime.fromtimestamp(int(info["eventData"]) / 1000, UTC)
        home = str(info["teamHome"]["description"])
        away = str(info["teamAway"]["description"])
        league = str(info["meetingDescription"])
        event_id = str(info["eventCode"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return []
    if not home or not away or not league or starts_at <= received_at:
        return []
    event_url = ladbrokes_event_url(tab, info)
    if event_url is None:
        return []
    result: list[Quote] = []
    for group in event.get("betGroupList", []):
        for odd_group in group.get("oddGroupList", []):
            if odd_group.get("oddGroupDescription") != "MATCH RESULT":
                continue
            prices: dict[str, Decimal] = {}
            for odd in odd_group.get("oddList", []):
                code = {1: "home", 2: "draw", 3: "away"}.get(odd.get("resultCode"))
                price = _price(odd.get("oddValue"))
                if code is None or price is None or code in prices:
                    return []
                prices[code] = price
            if set(prices) != {"home", "draw", "away"}:
                continue
            result.extend(Quote(
                source="ladbrokes", bookmaker="Ladbrokes", source_event_id=event_id,
                sport="soccer", league=league, home_team=home, away_team=away,
                starts_at=starts_at, market="moneyline_3way", outcome=outcome, odds=odds,
                period="full_time", collected_at=received_at, url=event_url,
            ) for outcome, odds in prices.items())
            return result
    return result


class LadbrokesSource:
    name = "ladbrokes"
    bookmaker = "Ladbrokes"
    host = "www.ladbrokes.be"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.ladbrokes_max_events
        self.poll_interval = max(1, settings.ladbrokes_poll_interval_seconds)
        self.stream_autostart = settings.ladbrokes_stream_enabled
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
            raise RuntimeError(f"Ladbrokes robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", PAGE_URL) or not parser.can_fetch("GoBetCollector", API_URL):
            raise RuntimeError("Ladbrokes robots.txt disallows schedule collection")
        self._robots_checked = True

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=45, follow_redirects=True, transport=self.transport,
                headers={
                    "User-Agent": "GoBetCollector/1.0", "Accept": "application/json, text/plain, */*",
                    "Referer": PAGE_URL, "x-eb-accept-language": "en_BE",
                    "x-eb-marketid": "5", "x-eb-platformid": "1",
                },
            ) as client:
                await self._check_robots(client)
                try:
                    response = await client.get(API_URL)
                    response.raise_for_status()
                except httpx.HTTPStatusError as error:
                    raise RuntimeError(f"Ladbrokes returned HTTP {error.response.status_code}") from None
                except httpx.RequestError as error:
                    raise RuntimeError(f"Ladbrokes network error: {type(error).__name__}") from None
                if len(response.content) > 5_000_000:
                    raise RuntimeError("Ladbrokes payload exceeds 5 MB")
                try:
                    payload = response.json()
                    if payload.get("code") != 1 or not isinstance(payload.get("result", {}).get("tabs"), list):
                        raise TypeError
                    tabs = payload["result"]["tabs"]
                except (ValueError, TypeError):
                    raise RuntimeError("Ladbrokes returned an invalid schedule response") from None
                if self.raw_repository is not None:
                    self.raw_repository.save_raw_snapshot(self.name, "prematch-homepage:next", payload)
            received_at = datetime.now(UTC)
            competition_urls: dict[tuple[str, int], str] = {}
            for tab in tabs:
                path = tab.get("breadCrumbInfo", {}).get("navigationPathData", [])
                if len(path) >= 2:
                    country = str(path[-2].get("code"))
                    meeting = path[-1].get("code")
                    if country and meeting is not None:
                        competition_urls[(country, int(meeting))] = tab["breadCrumbInfo"]["fullUrl"]
            seen_boards: set[Board] = set()
            events = payload["result"].get("events", [])
            if not isinstance(events, list):
                raise RuntimeError("Ladbrokes returned an invalid event list")
            for event in events[: self.max_events]:
                info = event.get("eventInfo", {})
                board = Board(self.name, self.bookmaker, str(info.get("eventCode")))
                seen_boards.add(board)
                key = (str(info.get("countryCode")), int(info.get("meetingCode", -1)))
                tab = {"breadCrumbInfo": {"fullUrl": competition_urls.get(key, "/calcio")}}
                quotes = parse_ladbrokes_event(tab, event, received_at)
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

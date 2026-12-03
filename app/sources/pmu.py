from __future__ import annotations

import asyncio
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://www.pmu.fr"
PAGE_URL = f"{BASE_URL}/sport/"
ROBOTS_URL = f"{BASE_URL}/robots.txt"
LAYOUT_URL = "https://control-panel.fra-hub.workload.shapegamescloud.com/pmusportsfr/api/layout/page/slug/landingpage"
OFFERING_URL = "https://eu.offering-api.kambicdn.com/offering/v2018/pmusportsfr/betoffer/event"


def _slug(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.casefold()).strip("-")


def layout_event_ids(value) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    def walk(item):
        if isinstance(item, dict):
            for key, child in item.items():
                if key == "event_id" and re.fullmatch(r"\d+", str(child)) and str(child) not in seen:
                    seen.add(str(child))
                    result.append(str(child))
                else:
                    walk(child)
        elif isinstance(item, list):
            for child in item:
                walk(child)
    walk(value)
    return result


def pmu_event_url(event: dict) -> str | None:
    try:
        event_id = int(event["id"])
        path = "/".join(_slug(str(item["name"])) for item in event["path"])
        participants = event["participants"]
        home = next(item for item in participants if item.get("home") is True)
        away = next(item for item in participants if item.get("home") is False)
        home_slug = _slug(str(home["name"]))
        away_slug = _slug(str(away["name"]))
    except (KeyError, TypeError, ValueError, StopIteration):
        return None
    if not path or not home_slug or not away_slug:
        return None
    return f"{BASE_URL}/sport/{path}/{home_slug}---{away_slug}/{event_id}"


def parse_pmu_event(
    event: dict, offers: list[dict], received_at: datetime,
    source_name: str = "pmu", bookmaker: str = "PMU", url_builder=pmu_event_url,
) -> list[Quote]:
    try:
        if event.get("sport") != "FOOTBALL" or event.get("state") != "NOT_STARTED":
            return []
        event_id = str(event["id"])
        home = str(event["homeName"])
        away = str(event["awayName"])
        league = str(event["group"])
        starts_at = datetime.fromisoformat(str(event["start"]).replace("Z", "+00:00"))
        participants = event["participants"]
        if any(item.get("scratched") is not False or item.get("nonRunner") is not False for item in participants):
            return []
    except (KeyError, TypeError, ValueError):
        return []
    if not home or not away or starts_at <= received_at:
        return []
    for offer in offers:
        if (
            offer.get("eventId") != event.get("id") or offer.get("criterion", {}).get("id") != 1001159858
            or offer.get("criterion", {}).get("lifetime") != "FULL_TIME"
            or offer.get("betOfferType", {}).get("id") != 2 or "MAIN" not in offer.get("tags", [])
            or len(offer.get("outcomes", [])) != 3
        ):
            continue
        prices: dict[str, Decimal] = {}
        for outcome in offer["outcomes"]:
            code = {"OT_ONE": "home", "OT_CROSS": "draw", "OT_TWO": "away"}.get(outcome.get("type"))
            try:
                odds = Decimal(str(outcome["odds"])) / Decimal(1000)
            except (InvalidOperation, KeyError, TypeError, ValueError):
                odds = None
            if code is None or code in prices or outcome.get("status") != "OPEN" or odds is None or not Decimal(1) < odds <= Decimal(1000):
                prices = {}
                break
            prices[code] = odds
        if set(prices) != {"home", "draw", "away"}:
            continue
        event_url = url_builder(event)
        if event_url is None:
            return []
        return [Quote(
            source=source_name, bookmaker=bookmaker, source_event_id=event_id,
            sport="soccer", league=league, home_team=home, away_team=away,
            starts_at=starts_at, market="moneyline_3way", outcome=outcome, odds=odds,
            period="full_time", collected_at=received_at, url=event_url,
        ) for outcome, odds in prices.items()]
    return []


class PMUSource:
    name = "pmu"
    bookmaker = "PMU"
    host = "eu.offering-api.kambicdn.com"
    is_demo = False
    snapshot_mode = "delta"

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
        response = await client.get(ROBOTS_URL)
        if response.status_code != 200:
            raise RuntimeError(f"PMU robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", PAGE_URL):
            raise RuntimeError("PMU robots.txt disallows sports collection")
        self._robots_checked = True

    async def _get_json(self, client: httpx.AsyncClient, url: str, params: dict, raw_endpoint: str):
        try:
            response = await client.get(url, params=params)
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"{self.bookmaker} returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"{self.bookmaker} network error: {type(error).__name__}") from None
        if len(response.content) > 5_000_000:
            raise RuntimeError(f"{self.bookmaker} payload exceeds 5 MB")
        try:
            payload = response.json()
        except ValueError:
            raise RuntimeError(f"{self.bookmaker} returned invalid JSON") from None
        if self.raw_repository is not None:
            self.raw_repository.save_raw_snapshot(self.name, raw_endpoint, payload)
        return payload

    async def _event_ids(self, client: httpx.AsyncClient) -> list[str]:
        layout = await self._get_json(client, LAYOUT_URL, {"lang": "fr-MC", "market": "FR"}, "layout:landingpage")
        return layout_event_ids(layout)

    def event_url(self, event: dict) -> str | None:
        return pmu_event_url(event)

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=45, follow_redirects=True, transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"},
            ) as client:
                await self._check_robots(client)
                event_ids = (await self._event_ids(client))[: self.max_events]
                payload = {"betOffers": [], "events": []}
                if event_ids:
                    payload = await self._get_json(client, f"{OFFERING_URL}/{','.join(event_ids)}", {
                        "channel_id": 1, "client_id": 200, "includeParticipants": "true",
                        "lang": "fr_MC", "market": "FR", "onlyMain": "true",
                    }, "betoffer:main")
            if not isinstance(payload.get("events"), list) or not isinstance(payload.get("betOffers"), list):
                raise RuntimeError(f"{self.bookmaker} returned an invalid betoffer response")
            received_at = datetime.now(UTC)
            events = {str(event.get("id")): event for event in payload["events"] if isinstance(event, dict) and event.get("id") is not None}
            offers_by_event: dict[str, list[dict]] = {}
            for offer in payload["betOffers"]:
                if isinstance(offer, dict):
                    offers_by_event.setdefault(str(offer.get("eventId")), []).append(offer)
            seen_boards: set[Board] = set()
            for event_id in event_ids:
                event = events.get(event_id)
                if event is None:
                    continue
                board = Board(self.name, self.bookmaker, event_id)
                seen_boards.add(board)
                quotes = parse_pmu_event(
                    event, offers_by_event.get(event_id, []), received_at,
                    source_name=self.name, bookmaker=self.bookmaker, url_builder=self.event_url,
                )
                yield QuoteBatch(tuple(quotes), replace_boards=True, clear_boards=() if quotes else (board,))
            for board in self._active_boards - seen_boards:
                yield QuoteBatch((), replace_boards=True, clear_boards=(board,))
            self._active_boards = seen_boards

    async def fetch(self) -> list[Quote]:
        return [quote async for batch in self.fetch_batches() for quote in batch.quotes]

    async def stream_batches(self):
        # PMU and Paf share the Kambi host lock; finish one poll so both run.
        async for batch in self.fetch_batches():
            yield batch
        await asyncio.sleep(self.poll_interval)



class PafSource(PMUSource):
    name = "paf"
    bookmaker = "Paf"
    page_url = "https://www.paf.fi/en/vedonlyonti"

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get("https://www.paf.fi/robots.txt")
        if response.status_code != 200:
            raise RuntimeError(f"Paf robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", self.page_url):
            raise RuntimeError("Paf robots.txt disallows sports collection")
        self._robots_checked = True

    async def _event_ids(self, client: httpx.AsyncClient) -> list[str]:
        now = datetime.now(UTC)
        start = (now - timedelta(hours=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        end = (now + timedelta(days=7)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        payload = await self._get_json(client, "https://eu.offering-api.kambicdn.com/coupon/v2018/paf/coupon/1679.json", {
            "categoryGroup": "list_view_competitions", "channel_id": 1, "client_id": 200,
            "endTime": end, "lang": "en_GB", "market": "FI", "maxNoOfEvents": 50,
            "minNoOfEvents": 0, "startTime": start,
        }, "coupon:1679")
        events = payload.get("events", [])
        if not isinstance(events, list):
            raise RuntimeError("Paf returned an invalid coupon response")
        result: list[str] = []
        seen: set[str] = set()
        for item in events:
            event_id = str(item.get("event", {}).get("id") or "")
            if event_id and event_id not in seen:
                seen.add(event_id)
                result.append(event_id)
        return result

    def event_url(self, event: dict) -> str | None:
        try:
            return f"https://www.paf.fi/en/vedonlyonti#event/{int(event['id'])}"
        except (KeyError, TypeError, ValueError):
            return None

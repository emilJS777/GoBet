from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

API_URL = "https://platform.vave.com/api/event/list"
ROBOTS_URL = "https://vave.com/robots.txt"
PAGE_URL = "https://vave.com/en/prematch"

# IDs are taken from Vave's public market descriptions/config, not from display positions.
MARKETS = {
    621: ("moneyline_3way", {1: "home", 2: "draw", 3: "away"}, None),
    545: ("double_chance", {9: "home_draw", 10: "home_away", 11: "draw_away"}, None),
    289: ("totals", {12: "over", 13: "under"}, "total"),
    1286: ("totals", {12: "over", 13: "under"}, "total"),
    1090: ("totals", {12: "over", 13: "under"}, "total"),
    557: ("asian_handicap", {1714: "home", 1715: "away"}, "hcp"),
    1091: ("asian_handicap", {1714: "home", 1715: "away"}, "hcp"),
    868: ("draw_no_bet", {4: "home", 5: "away"}, None),
    503: ("odd_even", {70: "odd", 72: "even"}, None),
    589: ("btts", {74: "yes", 76: "no"}, None),
}


def _relations_by_id(items) -> dict[int, dict]:
    return {int(item["id"]): item for item in items if isinstance(item, dict) and "id" in item}


def _line(specifiers, key: str | None) -> Decimal | None:
    if key is None:
        return None
    match = re.search(rf"(?:^|&){re.escape(key)}=(-?\d+(?:\.\d+)?)", str(specifiers or ""))
    if not match:
        return None
    try:
        return Decimal(match.group(1))
    except InvalidOperation:
        return None


def platform_event_url(domain: str, event: dict, league: dict) -> str | None:
    """Official Softlabs full-event route; never fall back to a platform home page."""
    try:
        league_id = int(event["leagueId"])
        event_id = int(event["id"])
    except (KeyError, TypeError, ValueError):
        return None
    league_slug = league.get("translationSlug") or league.get("defaultSlug")
    event_slug = event.get("translationSlug") or event.get("defaultSlug")
    if not all(isinstance(value, str) and re.fullmatch(r"[a-z0-9-]+", value) for value in (league_slug, event_slug)):
        return None
    return (
        f"https://{domain}/en/prematch/football/"
        f"{league_id}-{league_slug}/{event_id}-{event_slug}"
    )


def parse_platform_event(
    event: dict,
    relations: dict,
    received_at: datetime,
    source_name: str = "vave",
    bookmaker: str = "Vave",
    domain: str = "vave.com",
) -> list[Quote]:
    try:
        event_id = str(event["id"])
        competitors = _relations_by_id(relations.get("competitors", []))
        home = competitors[int(event["competitor1Id"])]["name"]
        away = competitors[int(event["competitor2Id"])]["name"]
        leagues = _relations_by_id(relations.get("league", []))
        league_data = leagues.get(int(event["leagueId"]), {})
        league = league_data.get("name") or "Football"
        starts_at = datetime.strptime(event["time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    except (KeyError, TypeError, ValueError):
        return []
    event_url = platform_event_url(domain, event, league_data)
    result: list[Quote] = []
    seen: set[tuple[str, Decimal | None, str]] = set()
    for market in relations.get("odds", {}).get(event_id, []):
        definition = MARKETS.get(market.get("id"))
        if not definition or market.get("status") != 1:
            continue
        canonical, outcome_map, specifier = definition
        line = _line(market.get("specifiers"), specifier)
        if specifier is not None and line is None:
            continue
        outcomes = {item.get("id"): item for item in market.get("outcomes", [])}
        if set(outcomes) != set(outcome_map):
            continue  # Never emit an incomplete or unknown settlement board.
        parsed_prices: dict[str, Decimal] = {}
        for outcome_id, outcome in outcome_map.items():
            item = outcomes[outcome_id]
            try:
                odds = Decimal(str(item["odds"]))
            except (InvalidOperation, KeyError, TypeError):
                parsed_prices = {}
                break
            if item.get("active") != 1 or not Decimal("1") < odds <= Decimal("1000"):
                parsed_prices = {}
                break
            parsed_prices[outcome] = odds
        if not parsed_prices:
            continue
        for outcome, odds in parsed_prices.items():
            key = (canonical, line, outcome)
            if key in seen:
                continue
            seen.add(key)
            result.append(Quote(
                source=source_name,
                bookmaker=bookmaker,
                source_event_id=event_id,
                sport="football",
                league=str(league),
                home_team=str(home),
                away_team=str(away),
                starts_at=starts_at,
                market=canonical,
                outcome=outcome,
                odds=odds,
                line=line,
                period="full_time",
                collected_at=received_at,
                url=event_url,
            ))
    return result


EXPECTED_MARKET_NAMES = {
    621: "1x2",
    545: "double chance",
    289: "total",
    1286: "asian total",
    1090: "asian total",
    557: "handicap",
    1091: "asian handicap",
    868: "draw no bet",
    503: "odd/even",
    589: "both teams to score",
}
EXPECTED_OUTCOME_NAMES = {
    1: "{$competitor1}", 2: "draw", 3: "{$competitor2}",
    4: "{$competitor1}", 5: "{$competitor2}",
    9: "{$competitor1} or draw",
    10: "{$competitor1} or {$competitor2}",
    11: "draw or {$competitor2}",
    12: "over {total}", 13: "under {total}",
    70: "odd", 72: "even", 74: "yes", 76: "no",
    1714: "{$competitor1} ({+hcp})", 1715: "{$competitor2} ({-hcp})",
}


def validate_market_definitions(market_items: list[dict], outcome_items: list[dict]) -> None:
    """Fail closed if provider IDs do not mean exactly what the parser expects."""
    markets = {int(item["i"]): str(item["n"]).casefold() for item in market_items}
    outcomes = {int(item["i"]): str(item["n"]).casefold() for item in outcome_items}
    errors = []
    for identifier, expected in EXPECTED_MARKET_NAMES.items():
        actual = markets.get(identifier)
        if actual != expected:
            errors.append(f"market {identifier}: expected {expected!r}, got {actual!r}")
    for identifier, expected in EXPECTED_OUTCOME_NAMES.items():
        actual = outcomes.get(identifier)
        if actual != expected.casefold():
            errors.append(f"outcome {identifier}: expected {expected!r}, got {actual!r}")
    if errors:
        raise RuntimeError("Softlabs definition mismatch: " + "; ".join(errors))


class VaveSource:
    name = "vave"
    bookmaker = "Vave"
    domain = "vave.com"
    host = "platform.vave.com"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        prefix = getattr(self, "settings_prefix", self.name.replace("-", "_"))
        self.max_events = getattr(settings, f"{prefix}_max_events")
        self.poll_interval = max(1, getattr(settings, f"{prefix}_poll_interval_seconds"))
        self.stream_autostart = getattr(settings, f"{prefix}_stream_enabled")
        self.api_url = f"https://platform.{self.domain}/api/event/list"
        self.robots_url = f"https://{self.domain}/robots.txt"
        self.page_url = f"https://{self.domain}/en/prematch"
        self.host = f"platform.{self.domain}"
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._robots_checked = False
        self._definitions_verified = False

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get(self.robots_url)
        if response.status_code != 200:
            raise RuntimeError(f"Vave robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", self.page_url):
            raise RuntimeError("Vave robots.txt disallows prematch collection")
        self._robots_checked = True


    async def _ensure_definitions(self, client: httpx.AsyncClient) -> None:
        if self._definitions_verified:
            return
        base = f"https://platform.{self.domain}/api/market-descriptions"
        try:
            market_response, outcome_response = await asyncio.gather(
                client.get(f"{base}/get-all-markets/en", params={"s": 1, "vm": 0, "_trlang": "en"}),
                client.get(f"{base}/get-all-outcomes/en", params={"s": 1, "_trlang": "en"}),
            )
            market_response.raise_for_status()
            outcome_response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"{self.bookmaker} definitions returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"{self.bookmaker} definitions network error: {type(error).__name__}") from None
        if len(market_response.content) > 8_000_000 or len(outcome_response.content) > 8_000_000:
            raise RuntimeError(f"{self.bookmaker} definitions exceed 8 MB")
        try:
            market_payload = market_response.json()
            outcome_payload = outcome_response.json()
            market_items = market_payload["data"]["items"]
            outcome_items = outcome_payload["data"]["items"]
            if not isinstance(market_items, list) or not isinstance(outcome_items, list):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            raise RuntimeError(f"{self.bookmaker} returned invalid market definitions") from None
        validate_market_definitions(market_items, outcome_items)
        if self.raw_repository is not None:
            self.raw_repository.save_raw_snapshot(self.name, "definitions:markets", market_payload)
            self.raw_repository.save_raw_snapshot(self.name, "definitions:outcomes", outcome_payload)
        self._definitions_verified = True

    async def fetch_batches(self):
        async with self._poll_lock:
            params = [
                ("lang", "en"),
                ("relations", "odds"),
                ("relations", "league"),
                ("relations", "competitors"),
                ("oddsExists_eq", "1"),
                ("main", "1"),
                ("period", "0"),
                ("sportId_eq", "1"),
                ("limit", str(self.max_events)),
                ("status_in", "0"),
                ("oddsBooster", "0"),
                ("isFavorite", "0"),
                ("isLive", "false"),
                ("_trlang", "en"),
            ]
            async with httpx.AsyncClient(
                timeout=40,
                follow_redirects=True,
                transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"},
            ) as client:
                await self._check_robots(client)
                await self._ensure_definitions(client)
                try:
                    response = await client.get(self.api_url, params=params)
                    response.raise_for_status()
                except httpx.HTTPStatusError as error:
                    raise RuntimeError(f"Vave returned HTTP {error.response.status_code}") from None
                except httpx.RequestError as error:
                    raise RuntimeError(f"Vave network error: {type(error).__name__}") from None
                if len(response.content) > 8_000_000:
                    raise RuntimeError("Vave payload exceeds 8 MB")
                try:
                    payload = response.json()
                    data = payload["data"]
                    if payload.get("status") != "ok" or not isinstance(data.get("items"), list):
                        raise ValueError
                except (ValueError, KeyError, TypeError):
                    raise RuntimeError("Vave returned an invalid event response") from None
                if self.raw_repository is not None:
                    self.raw_repository.save_raw_snapshot(self.name, "event/list:football", payload)
            received_at = datetime.now(UTC)
            seen_boards: set[Board] = set()
            for event in data["items"][: self.max_events]:
                board = Board(self.name, self.bookmaker, str(event["id"]))
                seen_boards.add(board)
                quotes = parse_platform_event(
                    event, data.get("relations", {}), received_at,
                    source_name=self.name, bookmaker=self.bookmaker, domain=self.domain,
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


class IvibetSource(VaveSource):
    name = "ivibet"
    bookmaker = "Ivibet"
    domain = "ivibet.com"


class NationalCasinoSource(VaveSource):
    name = "national-casino"
    bookmaker = "National Casino"
    domain = "nationalcasino.com"


class BizzoSource(VaveSource):
    name = "bizzo"
    bookmaker = "Bizzo Casino"
    domain = "bizzocasino.com"


class HellSpinSource(VaveSource):
    name = "hellspin"
    bookmaker = "HellSpin"
    domain = "hellspin.com"


class SlotsGemSource(VaveSource):
    name = "slotsgem"
    bookmaker = "SlotsGem"
    domain = "slotsgem.com"


class DragonSlotsSource(VaveSource):
    name = "dragonslots"
    bookmaker = "DragonSlots"
    domain = "dragonslots.com"


class TwentyBetSource(VaveSource):
    name = "20bet"
    settings_prefix = "twenty_bet"
    bookmaker = "20Bet"
    domain = "20bet.com"

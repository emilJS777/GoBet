from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch
from .concurrency import as_completed_bounded
from ..normalization import normalize_outcome

API_BASE = "https://odds-data.stake.com"


def _timestamp(milliseconds: int | float | None) -> datetime:
    return datetime.fromtimestamp(milliseconds / 1000, UTC) if milliseconds else datetime.now(UTC)


def _line(market: dict, key: str) -> Decimal | None:
    text = " ".join((market.get("specifiers") or "", market.get("extendedSpecifiers") or ""))
    aliases = {"total": ("total", "points", "goals"), "handicap": ("handicap", "spread", "line")}
    for candidate in aliases[key]:
        match = re.search(rf"(?:^|[|,&\s]){candidate}=(-?\d+(?:\.\d+)?)", text)
        if match:
            return Decimal(match.group(1))
    return None


def _canonical(market: dict, outcome_names: list[str], sport: str) -> str | None:
    name = str(market.get("name", "")).casefold()
    if "double chance" in name:
        return "double_chance"
    if "draw no bet" in name:
        return "draw_no_bet"
    if "half time / full time" in name or "halftime/fulltime" in name:
        return "ht_ft"
    if "both teams to score" in name:
        return "btts"
    if "odd/even" in name or "odd even" in name:
        return "odd_even"
    if "handicap" in name or "spread" in name:
        return "asian_handicap"
    if "total" in name or "over/under" in name:
        return "totals"
    if "match winner" in name or "moneyline" in name or "1x2" in name or "match result" in name:
        return "moneyline_3way" if len(outcome_names) == 3 or sport == "soccer" else "moneyline_2way"
    return None


def _outcome(name: str, market: str, home: str, away: str) -> str | None:
    normalized = name.strip().casefold()
    if normalized == home.casefold():
        return "home"
    if normalized == away.casefold():
        return "away"
    if market == "double_chance" and " or " in normalized:
        parts = []
        for part in normalized.split(" or "):
            if part == home.casefold():
                parts.append("home")
            elif part == away.casefold():
                parts.append("away")
            elif part in {"draw", "tie", "x"}:
                parts.append("draw")
        if set(parts) == {"home", "draw"}:
            return "home_draw"
        if set(parts) == {"home", "away"}:
            return "home_away"
        if set(parts) == {"draw", "away"}:
            return "draw_away"
    aliases = {
        "draw": "draw", "tie": "draw", "x": "draw", "over": "over", "under": "under",
        "yes": "yes", "no": "no", "odd": "odd", "even": "even",
        "home or draw": "home_draw", "1x": "home_draw", "home or away": "home_away", "12": "home_away",
        "draw or away": "draw_away", "x2": "draw_away",
    }
    if normalized in aliases:
        return aliases[normalized]
    if market == "ht_ft":
        parts = re.split(r"\s*[/\-]\s*", normalized)
        mapped = []
        for part in parts:
            if part == home.casefold():
                mapped.append("home")
            elif part == away.casefold():
                mapped.append("away")
            elif part in {"draw", "tie", "x"}:
                mapped.append("draw")
        if len(mapped) == 2:
            return f"{mapped[0]}_{mapped[1]}"
    return normalize_outcome(normalized) if normalized in {"home", "away", "draw", "over", "under", "yes", "no"} else None


class StakeSource:
    name = "stake"
    bookmaker = "Stake"
    host = "odds-data.stake.com"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        if not settings.stake_api_key:
            raise ValueError("STAKE_API_KEY is required")
        self.api_key = settings.stake_api_key
        self.sports = settings.stake_sports
        self.max_tournaments = settings.stake_max_tournaments
        self.poll_interval = max(1, settings.stake_poll_interval_seconds)
        self.parallelism = max(1, settings.collection_source_parallelism)
        self.stream_autostart = settings.stake_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._updated: dict[str, int] = {}
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()

    async def _get(self, client: httpx.AsyncClient, path: str) -> dict | list:
        try:
            response = await client.get(f"{API_BASE}{path}", headers={"X-API-KEY": self.api_key, "Accept": "application/json"})
            response.raise_for_status()
            payload = response.json()
            if self.raw_repository is not None:
                self.raw_repository.save_raw_snapshot(self.name, path, payload)
            return payload
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Stake returned HTTP {error.response.status_code} for {path}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Stake network error for {path}: {type(error).__name__}") from None
        except ValueError:
            raise RuntimeError(f"Stake returned invalid JSON for {path}") from None

    def parse_fixture(self, fixture_info: dict, payload: dict, sport: str, league: str, received_at: datetime) -> list[Quote]:
        fixture = payload.get("fixture", payload)
        competitors = fixture_info.get("competitors") or fixture.get("competitors") or []
        if len(competitors) < 2:
            return []
        home, away = competitors[0], competitors[1]
        fixture_id = str(fixture_info.get("id") or fixture.get("id") or fixture_info["slug"])
        start = fixture_info.get("startTime") or fixture.get("date")
        result: list[Quote] = []
        for group in fixture.get("groups", []):
            for market in group.get("markets", []):
                if market.get("status") != "active":
                    continue
                outcomes = [item for item in market.get("outcomes", []) if item.get("active") is True]
                canonical = _canonical(market, [str(item.get("name")) for item in outcomes], sport)
                if not canonical:
                    continue
                try:
                    line = None
                    if canonical == "totals":
                        line = _line(market, "total")
                    elif canonical == "asian_handicap":
                        line = _line(market, "handicap")
                    if canonical in {"totals", "asian_handicap"} and line is None:
                        continue
                    for outcome in outcomes:
                        mapped = _outcome(str(outcome["name"]), canonical, home, away)
                        if not mapped:
                            continue
                        odds = Decimal(str(outcome["odds"]))
                        if odds <= 1:
                            continue
                        result.append(Quote(
                            source=self.name,
                            bookmaker=self.bookmaker,
                            source_event_id=fixture_id,
                            sport=sport,
                            league=league,
                            home_team=home,
                            away_team=away,
                            starts_at=_timestamp(start),
                            market=canonical,
                            outcome=mapped,
                            odds=odds,
                            line=line,
                            collected_at=received_at,
                            url="https://stake.com/sports",
                        ))
                except (InvalidOperation, ValueError, KeyError):
                    continue
        return result

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(timeout=25, follow_redirects=False, transport=self.transport) as client:
                sports_payload = await self._get(client, "/sports")
                sports = sports_payload if isinstance(sports_payload, list) else sports_payload.get("sports", [])
                configured = set(self.sports)
                selected = [sport for sport in sports if sport.get("slug") in configured and sport.get("enabled", True)]
                tournaments: list[tuple[str, str, str, str]] = []
                for sport in selected:
                    slug = sport["slug"]
                    categories_payload = await self._get(client, f"/sports/{slug}/categories")
                    for category in categories_payload.get("categories", []):
                        if not category.get("enabled", True):
                            continue
                        category_slug = category["slug"]
                        payload = await self._get(client, f"/sports/{slug}/{category_slug}/tournaments")
                        for tournament in payload.get("tournaments", []):
                            if tournament.get("enabled", True):
                                tournaments.append((slug, category_slug, tournament["slug"], tournament.get("name") or tournament["slug"]))
                if self.max_tournaments > 0:
                    tournaments = tournaments[: self.max_tournaments]
                seen_boards: set[Board] = set()
                for sport, category, tournament, league in tournaments:
                    payload = await self._get(client, f"/sports/{sport}/{category}/{tournament}/fixtures")
                    changed = []
                    for fixture in payload.get("fixtures", []):
                        if not fixture.get("enabled", True) or fixture.get("blacklisted") or len(fixture.get("competitors", [])) < 2:
                            continue
                        updated = int(fixture.get("updatedAt") or 0)
                        fixture_id = str(fixture["id"])
                        board = Board(self.name, self.bookmaker, fixture_id)
                        seen_boards.add(board)
                        if not updated or self._updated.get(fixture_id) != updated:
                            changed.append((fixture, updated))

                    def fixture_task(fixture, updated):
                        async def fetch_fixture():
                            return fixture, updated, await self._get(client, f"/fixtures/{fixture['slug']}")
                        return fetch_fixture

                    factories = [fixture_task(fixture, updated) for fixture, updated in changed]
                    async for fixture, updated, detail in as_completed_bounded(factories, self.parallelism):
                        received_at = datetime.now(UTC)
                        fixture_id = str(fixture["id"])
                        board = Board(self.name, self.bookmaker, fixture_id)
                        quotes = self.parse_fixture(fixture, detail, sport, league, received_at)
                        yield QuoteBatch(tuple(quotes), replace_boards=True, clear_boards=() if quotes else (board,))
                        if updated:
                            self._updated[fixture_id] = updated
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

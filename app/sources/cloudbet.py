from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch
from .concurrency import as_completed_bounded
from ..normalization import normalize_outcome

API_BASE = "https://sports-api.cloudbet.com/pub/v2/odds"


def cloudbet_event_url(event: dict, competition: dict) -> str | None:
    sport_data = event.get("sport") or competition.get("sport") or {}
    competition_data = event.get("competition") or competition
    sport = sport_data.get("key")
    key = competition_data.get("key")
    try:
        event_id = int(event["id"])
    except (KeyError, TypeError, ValueError):
        return None
    if not isinstance(sport, str) or not isinstance(key, str):
        return None
    slug = key.removeprefix(f"{sport}-")
    if not all(re.fullmatch(r"[a-z0-9-]+", value or "") for value in (sport, slug)):
        return None
    return f"https://www.cloudbet.com/en/sports/{sport}/{slug}/{event_id}"


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _period(submarket_key: str) -> str:
    periods = set()
    for part in submarket_key.split("&"):
        if part.startswith("period="):
            periods.add(part.split("=", 1)[1])
    if "1h" in periods or "ht" in periods:
        return "first_half"
    if "2h" in periods:
        return "second_half"
    for index in range(1, 10):
        if f"q{index}" in periods or f"p{index}" in periods:
            return f"period_{index}"
    return "full_time"


def _canonical_market(key: str, outcomes: set[str]) -> str | None:
    name = key.split(".", 1)[-1]
    if name in {"moneyline", "1x2", "matchOdds", "match_odds"}:
        return "moneyline_3way" if "draw" in outcomes or key.startswith("soccer.") else "moneyline_2way"
    if name in {"asian_handicap", "handicap", "runLine", "run_line"} or name.startswith(("asian_handicap_", "handicap_")):
        return "asian_handicap"
    if name in {"totals", "total_goals", "totalGoals", "total"} or name.startswith(("totals_", "total_goals_")):
        return "totals"
    if name == "double_chance":
        return "double_chance"
    if name == "draw_no_bet":
        return "draw_no_bet"
    if name == "halftime_fulltime_result":
        return "ht_ft"
    if name == "odd_even":
        return "odd_even"
    if name in {"both_teams_to_score", "btts"}:
        return "btts"
    if name in {"team_total_home", "team_total_away"}:
        return name
    if name == "first_team_to_score":
        return "first_team_to_score"
    if name == "last_team_to_score":
        return "last_team_to_score"
    return None


def _params(value: str, key: str) -> str | None:
    for part in value.split("&"):
        if part.startswith(f"{key}="):
            return part.split("=", 1)[1]
    return None


class CloudbetSource:
    name = "cloudbet"
    bookmaker = "Cloudbet"
    host = "sports-api.cloudbet.com"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        if not settings.cloudbet_api_key:
            raise ValueError("CLOUDBET_API_KEY is required")
        self.api_key = settings.cloudbet_api_key
        self.sports = settings.cloudbet_sports
        self.max_competitions = settings.cloudbet_max_competitions
        self.poll_interval = max(1, settings.cloudbet_poll_interval_seconds)
        self.parallelism = max(1, settings.collection_source_parallelism)
        self.stream_autostart = settings.cloudbet_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._sequences: dict[str, str] = {}
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()

    async def _get(self, client: httpx.AsyncClient, path: str) -> dict:
        try:
            response = await client.get(f"{API_BASE}{path}", headers={"X-API-Key": self.api_key, "Accept": "application/json"})
            response.raise_for_status()
            payload = response.json()
            if self.raw_repository is not None:
                self.raw_repository.save_raw_snapshot(self.name, path, payload)
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Cloudbet returned HTTP {error.response.status_code} for {path}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Cloudbet network error for {path}: {type(error).__name__}") from None
        except ValueError:
            raise RuntimeError(f"Cloudbet returned invalid JSON for {path}") from None
        if not isinstance(payload, dict):
            raise RuntimeError(f"Cloudbet returned an unexpected payload for {path}")
        return payload

    def parse_event(self, event: dict, competition: dict, received_at: datetime) -> list[Quote]:
        if not event.get("home") or not event.get("away"):
            return []
        sport = (event.get("sport") or competition.get("sport") or {}).get("key", "unknown")
        event_id = str(event["id"])
        event_url = cloudbet_event_url(event, competition)
        candidates: dict[tuple, tuple[int, Quote]] = {}
        for market_key, market in (event.get("markets") or {}).items():
            for submarket_key, submarket in (market.get("submarkets") or {}).items():
                selections = submarket.get("selections") or []
                try:
                    submarket_sequence = int(submarket.get("sequence", 0))
                except (TypeError, ValueError):
                    submarket_sequence = 0
                canonical = _canonical_market(market_key, {str(item.get("outcome")) for item in selections})
                if not canonical:
                    continue
                for selection in selections:
                    if selection.get("status") != "SELECTION_ENABLED" or selection.get("side", "BACK") != "BACK":
                        continue
                    params = selection.get("params") or ""
                    # Player-specific and other multi-dimensional props need a separate entity model.
                    if "player=" in params:
                        continue
                    line_value = _params(params, "handicap") if canonical == "asian_handicap" else _params(params, "total")
                    try:
                        line = Decimal(line_value) if line_value is not None else None
                        if canonical in {"totals", "team_total_home", "team_total_away", "asian_handicap"} and line is None:
                            continue
                        odds = Decimal(str(selection["price"]))
                        if odds <= 1:
                            continue
                        outcome = normalize_outcome(str(selection["outcome"]))
                        quote = Quote(
                            source=self.name,
                            bookmaker=self.bookmaker,
                            source_event_id=event_id,
                            sport=sport,
                            league=competition.get("name") or competition.get("key") or "Cloudbet",
                            home_team=event["home"]["name"],
                            away_team=event["away"]["name"],
                            starts_at=_timestamp(event["startTime"]),
                            market=canonical,
                            outcome=outcome,
                            odds=odds,
                            line=line,
                            period=_period(submarket_key),
                            collected_at=received_at,
                            url=event_url,
                        )
                        candidate_key = (
                            canonical, outcome, quote.period,
                            "" if line is None else format(line.normalize(), "f"),
                        )
                        if candidate_key not in candidates or submarket_sequence >= candidates[candidate_key][0]:
                            candidates[candidate_key] = (submarket_sequence, quote)
                    except (KeyError, InvalidOperation, ValueError):
                        continue
        return [quote for _, quote in candidates.values()]

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(timeout=25, follow_redirects=False, transport=self.transport) as client:
                sports_payload = await self._get(client, "/sports")
                configured = set(self.sports)
                sports = [sport for sport in sports_payload.get("sports", []) if sport.get("key") in configured and sport.get("eventCount", 0) > 0]
                competitions: list[tuple[dict, dict]] = []
                for sport in sports:
                    payload = await self._get(client, f"/sports/{sport['key']}")
                    for category in payload.get("categories", []):
                        for competition in category.get("competitions", []):
                            if competition.get("eventCount", 0) > 0:
                                competitions.append((competition, {"name": competition["name"], "key": competition["key"], "sport": sport}))
                competitions.sort(key=lambda item: item[0].get("eventCount", 0), reverse=True)
                if self.max_competitions > 0:
                    competitions = competitions[: self.max_competitions]
                seen_boards: set[Board] = set()

                def competition_task(competition_info, sport_info):
                    competition = {**competition_info, **sport_info}
                    async def fetch_competition():
                        return competition, await self._get(client, f"/competitions/{competition_info['key']}")
                    return fetch_competition

                factories = [competition_task(info, sport_info) for info, sport_info in competitions]
                async for competition, payload in as_completed_bounded(factories, self.parallelism):
                    received_at = datetime.now(UTC)
                    for event in payload.get("events", []):
                        event_id = str(event.get("id"))
                        board = Board(self.name, self.bookmaker, event_id)
                        seen_boards.add(board)
                        sequence = str(event.get("sequence", ""))
                        if sequence and self._sequences.get(event_id) == sequence:
                            continue
                        quotes = self.parse_event(event, competition, received_at)
                        yield QuoteBatch(tuple(quotes), replace_boards=True, clear_boards=() if quotes else (board,))
                        if sequence:
                            self._sequences[event_id] = sequence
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

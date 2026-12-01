from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import re
from urllib.parse import urlsplit

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch
from .roobet import _canonical, _outcome, _period

GRAPHQL_URL = "https://shuffle.com/main-api/graphql/sports/graphql-sports"
QUERY = """query GetSportsContentHomePage($popularSportsCompetitionsArgs: GetHomePageSportsCompetitionsArgs!, $language: Language) {
  sportsContentHomePage: sportsContentHomePageV2(
    popularSportsCompetitionsArgs: $popularSportsCompetitionsArgs
    language: $language
  )
}"""


def shuffle_event_url(fixture: dict) -> str | None:
    competition = fixture.get("competition") or {}
    category = competition.get("category") or {}
    sport = str(category.get("sports", "")).casefold().replace("_", "-")
    parts = (sport, category.get("slug"), competition.get("slug"), fixture.get("slug"))
    if not all(isinstance(value, str) and re.fullmatch(r"[a-z0-9-]+", value) for value in parts):
        return None
    return "https://shuffle.com/sports/" + "/".join(parts)


class ShuffleSource:
    name = "shuffle"
    bookmaker = "Shuffle"
    host = "shuffle.com"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.shuffle_max_events
        self.poll_interval = max(1, settings.shuffle_poll_interval_seconds)
        self.stream_autostart = settings.shuffle_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._definitions: dict[str, dict] = {}

    async def _post(self, client: httpx.AsyncClient, body: dict):
        try:
            response = await client.post(GRAPHQL_URL, json=body, headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"})
            response.raise_for_status()
            if len(response.content) > 5_000_000:
                raise RuntimeError("Shuffle payload exceeds 5 MB")
            payload = response.json()
            if "errors" in payload:
                raise RuntimeError("Shuffle returned a GraphQL error")
            if self.raw_repository is not None:
                self.raw_repository.save_raw_snapshot(self.name, "GetSportsContentHomePage", payload.get("data", payload))
            return payload.get("data", payload)
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Shuffle returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Shuffle network error: {type(error).__name__}") from None
        except ValueError:
            raise RuntimeError("Shuffle returned invalid JSON") from None

    async def _ensure_definitions(self) -> None:
        if self._definitions:
            return
        url = "https://api-g-c7818b61-607.sptpub.com/api/v3/descriptions/brand/2186449803775455232/markets/en"
        async with httpx.AsyncClient(headers={"User-Agent": "GoBetCollector/1.0"}, timeout=30) as client:
            response = await client.get(url)
            response.raise_for_status()
            self._definitions = response.json()

    def parse_fixture(self, fixture: dict, received_at: datetime) -> list[Quote]:
        competitors = fixture.get("competitors", [])
        home = next((item for item in competitors if item.get("isHome") is True), None)
        away = next((item for item in competitors if item.get("isHome") is False), None)
        if not home or not away:
            return []
        competition = fixture.get("competition", {})
        sport = str(competition.get("category", {}).get("sports", "unknown")).casefold()
        league = competition.get("name") or "Shuffle"
        result: list[Quote] = []
        info = fixture.get("defaultMarketsInfo", {})
        groups = info.get("threewayDefaultMarkets") or ([info["defaultMarket"]] if info.get("defaultMarket") else [])
        for group in groups:
            display = group.get("display", {})
            definition = self._definitions.get(str(display.get("typeId")))
            if not definition:
                continue
            canonical = _canonical(definition)
            if not canonical:
                continue
            for odds in group.get("odds", []):
                if odds.get("status") != "OPEN":
                    continue
                for selection in odds.get("selections", []):
                    if selection.get("status") != "TRADING":
                        continue
                    try:
                        provider_id = str(selection["providerId"])
                        outcome_id = provider_id.rsplit("/", 1)[-1].split("?")[0]
                        outcome = _outcome(canonical, outcome_id)
                        if not outcome:
                            continue
                        if Decimal(str(selection["oddsDenominator"])) == 0:
                            continue
                        odds_value = Decimal(str(selection["oddsNumerator"])) / Decimal(str(selection["oddsDenominator"]))
                        if odds_value <= 1:
                            continue
                        variant = provider_id.split("?", 1)[1] if "?" in provider_id else ""
                        line = _line_from_variant(variant, canonical, selection)
                        if canonical in {"totals", "team_total_home", "team_total_away", "asian_handicap"} and line is None:
                            continue
                        result.append(Quote(
                            source=self.name,
                            bookmaker=self.bookmaker,
                            source_event_id=str(fixture["id"]),
                            sport=sport,
                            league=league,
                            home_team=home["displayName"],
                            away_team=away["displayName"],
                            starts_at=datetime.fromisoformat(fixture["startTime"].replace("Z", "+00:00")),
                            market=canonical,
                            outcome=outcome,
                            odds=odds_value,
                            line=line,
                            period=_period(str(definition.get("name", "")), variant),
                            collected_at=received_at,
                            url=shuffle_event_url(fixture),
                        ))
                    except (InvalidOperation, ValueError, KeyError):
                        continue
        return result

    async def fetch_batches(self):
        async with self._poll_lock:
            await self._ensure_definitions()
            async with httpx.AsyncClient(timeout=40, follow_redirects=True, transport=self.transport) as client:
                body = {
                    "operationName": "GetSportsContentHomePage",
                    "variables": {"popularSportsCompetitionsArgs": {"competitionsPerSport": 3, "fixturesPerCompetition": 3}, "language": "en"},
                    "extensions": {"clientLibrary": {"name": "@apollo/client", "version": "4.2.9"}},
                    "query": QUERY,
                }
                payload = await self._post(client, body)
                items = payload.get("sportsContentHomePage", {}).get("featuredEvents", {}).get("items", [])[: self.max_events]
                seen_boards: set[Board] = set()
                received_at = datetime.now(UTC)
                for item in items:
                    fixture = item["fixture"]
                    board = Board(self.name, self.bookmaker, str(fixture["id"]))
                    seen_boards.add(board)
                    quotes = self.parse_fixture(fixture, received_at)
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


def _line_from_variant(variant: str, canonical: str, selection: dict) -> Decimal | None:
    if "LINE" in selection.get("variantData", {}):
        try:
            return Decimal(str(selection["variantData"]["LINE"]))
        except InvalidOperation:
            return None
    if canonical in {"totals", "team_total_home", "team_total_away"}:
        match = re.search(r"total=(-?\d+(?:\.\d+)?)", variant)
    else:
        match = re.search(r"hcp=(-?\d+(?:\.\d+)?)", variant)
    return Decimal(match.group(1)) if match else None

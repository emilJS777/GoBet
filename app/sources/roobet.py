from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

API_BASE = "https://api-g-c7818b61-607.sptpub.com/api"
HEADERS = {"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"}


def _period(name: str, variant: str) -> str:
    lowered = name.casefold()
    if lowered.startswith("1st half"):
        return "first_half"
    if lowered.startswith("2nd half"):
        return "second_half"
    set_match = re.search(r"setnr=(\d+)", variant)
    map_match = re.search(r"mapnr=(\d+)", variant)
    if set_match:
        return f"period_{set_match.group(1)}"
    if map_match:
        return f"period_{map_match.group(1)}"
    return "full_time"


def _canonical(definition: dict) -> str | None:
    name = str(definition.get("name", "")).casefold()
    market_type = definition.get("market_type")
    if "first team to score" in name:
        return "first_team_to_score"
    if "last team to score" in name:
        return "last_team_to_score"
    if market_type == "Result":
        if "double chance" in name:
            return "double_chance"
        if "draw no bet" in name:
            return "draw_no_bet"
        if "halftime/fulltime" in name:
            return "ht_ft"
        if name == "1x2" or "match result" in name:
            return "moneyline_3way"
        if "winner" in name or "moneyline" in name:
            return "moneyline_2way"
    elif market_type == "Total":
        if "{$competitor1}" in name:
            return "team_total_home"
        if "{$competitor2}" in name:
            return "team_total_away"
        if "corner" in name:
            return "totals_corners"
        return "totals"
    elif market_type == "Handicap":
        return "european_handicap" if "3-way" in name else "asian_handicap"
    elif market_type == "YesNo":
        if "both teams to score" in name:
            return "btts"
        return "yes_no_" + re.sub(r"[^a-z0-9]+", "_", name).strip("_")
    elif market_type == "OddEven":
        return "odd_even"
    return None


def _outcome(canonical: str, outcome_id: str) -> str | None:
    if canonical == "double_chance":
        return {"9": "home_draw", "10": "home_away", "11": "draw_away"}.get(outcome_id)
    if canonical == "ht_ft":
        return {
            "418": "home_home", "420": "home_draw", "422": "home_away",
            "424": "draw_home", "426": "draw_draw", "428": "draw_away",
            "430": "away_home", "432": "away_draw", "434": "away_away",
        }.get(outcome_id)
    if canonical in {"first_team_to_score", "last_team_to_score"}:
        return {"6": "home", "7": "none", "8": "away"}.get(outcome_id)
    if canonical == "european_handicap":
        return {"1711": "home", "1712": "draw", "1713": "away"}.get(outcome_id)
    if canonical == "asian_handicap":
        return {"1714": "home", "1715": "away"}.get(outcome_id)
    if canonical in {"totals", "totals_corners", "team_total_home", "team_total_away"}:
        return {"12": "over", "13": "under"}.get(outcome_id)
    if canonical == "btts" or canonical.startswith("yes_no_"):
        return {"74": "yes", "76": "no"}.get(outcome_id)
    if canonical == "odd_even":
        return {"70": "odd", "72": "even"}.get(outcome_id)
    return {"1": "home", "2": "draw", "3": "away", "4": "home", "5": "away"}.get(outcome_id)


def _line(variant: str, canonical: str) -> Decimal | None:
    key = "total" if canonical in {"totals", "totals_corners", "team_total_home", "team_total_away"} else "hcp"
    match = re.search(rf"{key}=(-?\d+(?:\.\d+)?)", variant)
    return Decimal(match.group(1)) if match else None


class RoobetSource:
    name = "roobet"
    bookmaker = "Roobet"
    host = "api-g-c7818b61-607.sptpub.com"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None, api_base: str = API_BASE, source_name: str = "roobet", bookmaker: str = "Roobet"):
        self.api_base = api_base
        self.name = source_name
        self.bookmaker = bookmaker
        self.host = urlsplit(api_base).hostname or self.name
        self.brand_id = settings.roobet_brand_id
        self.feed_id = settings.roobet_feed_id
        self.max_events = settings.roobet_max_events
        self.poll_interval = max(1, settings.roobet_poll_interval_seconds)
        self.stream_autostart = settings.roobet_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._last_version = ""
        self._active_boards: set[Board] = set()
        self._market_definitions: dict[str, dict] = {}
        self._poll_lock = asyncio.Lock()

    async def _get(self, client: httpx.AsyncClient, url: str):
        try:
            response = await client.get(url, headers=HEADERS)
            response.raise_for_status()
            if len(response.content) > 5_000_000:
                raise RuntimeError("Roobet payload exceeds 5 MB")
            payload = response.json()
            if self.raw_repository is not None:
                parsed = urlsplit(url)
                self.raw_repository.save_raw_snapshot(self.name, f"{parsed.scheme}://{parsed.netloc}{parsed.path}", payload)
            return payload
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Roobet returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Roobet network error: {type(error).__name__}") from None
        except ValueError:
            raise RuntimeError("Roobet returned invalid JSON") from None

    def parse_event(self, event_id: str, event: dict, payload: dict, received_at: datetime) -> list[Quote]:
        desc = event.get("desc") or {}
        competitors = desc.get("competitors") or []
        if len(competitors) < 2:
            return []
        home, away = competitors[0]["name"], competitors[1]["name"]
        sport = (payload.get("sports", {}).get(str(desc.get("sport"))) or {}).get("slug") or (payload.get("sports", {}).get(str(desc.get("sport"))) or {}).get("name") or "unknown"
        tournament = payload.get("tournaments", {}).get(str(desc.get("tournament")), {})
        category = payload.get("categories", {}).get(str(desc.get("category")), {})
        league = tournament.get("name") or category.get("name") or "Roobet"
        result: list[Quote] = []
        for market_id, variants in (event.get("markets") or {}).items():
            definition = self._market_definitions.get(str(market_id))
            if not definition:
                continue
            canonical = _canonical(definition)
            if not canonical:
                continue
            for variant, outcomes in variants.items():
                line = _line(variant, canonical)
                if canonical in {"totals", "totals_corners", "team_total_home", "team_total_away", "asian_handicap", "european_handicap"} and line is None:
                    continue
                for outcome_id, price in outcomes.items():
                    if not isinstance(price, dict) or price.get("b") == 1:
                        continue
                    try:
                        odds = Decimal(str(price.get("k")))
                        if odds <= 1:
                            continue
                        outcome = _outcome(canonical, str(outcome_id))
                        if not outcome:
                            continue
                        result.append(Quote(
                            source=self.name,
                            bookmaker=self.bookmaker,
                            source_event_id=event_id,
                            sport=sport,
                            league=league,
                            home_team=home,
                            away_team=away,
                            starts_at=datetime.fromtimestamp(desc["scheduled"], UTC),
                            market=canonical,
                            outcome=outcome,
                            odds=odds,
                            line=line,
                            period=_period(str(definition.get("name", "")), variant),
                            collected_at=received_at,
                            url="https://roobet.com/sports",
                        ))
                    except (InvalidOperation, ValueError, KeyError):
                        continue
        return result

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(timeout=30, follow_redirects=True, transport=self.transport) as client:
                if not self._market_definitions:
                    self._market_definitions = await self._get(client, f"{self.api_base}/v3/descriptions/brand/{self.brand_id}/markets/en")
                payload = await self._get(client, f"{self.api_base}/v4/prematch/brand/{self.brand_id}/en/{self.feed_id}")
                version = str(payload.get("version", ""))
                if version and version == self._last_version:
                    return
                seen_boards: set[Board] = set()
                received_at = datetime.now(UTC)
                processed = 0
                for event_id, event in (payload.get("events") or {}).items():
                    if not isinstance(event, dict) or not event.get("desc"):
                        continue
                    if processed >= self.max_events:
                        break
                    processed += 1
                    board = Board(self.name, self.bookmaker, event_id)
                    seen_boards.add(board)
                    quotes = self.parse_event(event_id, event, payload, received_at)
                    yield QuoteBatch(tuple(quotes), replace_boards=True, clear_boards=() if quotes else (board,))
                for board in self._active_boards - seen_boards:
                    yield QuoteBatch((), replace_boards=True, clear_boards=(board,))
                self._active_boards = seen_boards
                if version:
                    self._last_version = version

    async def fetch(self) -> list[Quote]:
        return [quote async for batch in self.fetch_batches() for quote in batch.quotes]

    async def stream_batches(self):
        while True:
            async for batch in self.fetch_batches():
                yield batch
            await asyncio.sleep(self.poll_interval)

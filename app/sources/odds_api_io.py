from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

import httpx
import websockets

from ..config import Settings
from ..markets import line_required, outcomes_for_market
from ..models import Board, Quote, QuoteBatch
from ..normalization import normalize_outcome

API_BASE = "https://api.odds-api.io/v3"
WS_BASE = "wss://api.odds-api.io/v3/ws"


def _chunks(values: list[str], size: int):
    for index in range(0, len(values), size):
        yield values[index:index + size]


def _slug(value: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", value.casefold())).strip("_")


def _timestamp(value: str | int | float | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, UTC)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _period(market_name: str) -> tuple[str, str]:
    suffixes = (
        (" First 5 Innings", "first_5_innings"),
        (" 1st Period", "period_1"), (" 2nd Period", "period_2"),
        (" 3rd Period", "period_3"), (" 1st Half", "first_half"),
        (" 2nd Half", "second_half"), (" HT", "first_half"),
        (" 2H", "second_half"), (" Regulation", "regulation"),
    )
    for suffix, period in suffixes:
        if market_name.endswith(suffix):
            # First 5 Innings is a prefix in the provider's actual market names.
            return market_name[: -len(suffix)], period
    if market_name.startswith("First 5 Innings "):
        return market_name[len("First 5 Innings "):], "first_5_innings"
    return market_name, "full_time"


def _ht_ft_outcome(label: str) -> str | None:
    aliases = {"1": "home", "home": "home", "x": "draw", "draw": "draw", "2": "away", "away": "away"}
    parts = re.split(r"\s*[/\-]\s*", label.strip())
    if len(parts) != 2:
        return None
    first = aliases.get(parts[0].casefold())
    second = aliases.get(parts[1].casefold())
    return f"{first}_{second}" if first and second else None


class OddsApiIoSource:
    name = "odds-api-io"
    is_demo = False
    bootstrap_before_stream = True

    def __init__(self, settings: Settings):
        if not settings.odds_api_io_key:
            raise ValueError("ODDS_API_IO_KEY is required")
        self.api_key = settings.odds_api_io_key
        self.sports = settings.odds_api_io_sports
        self.bookmakers = settings.odds_api_io_bookmakers
        self.markets = settings.odds_api_io_markets[:40]
        self.max_events = settings.odds_api_io_max_events
        self.status = settings.odds_api_io_status
        self.stream_autostart = settings.odds_api_io_stream_enabled
        self.events: dict[str, dict] = {}
        self.last_seq = 0

    async def _get(self, client: httpx.AsyncClient, path: str, params: dict | None = None) -> httpx.Response:
        try:
            response = await client.get(
                f"{API_BASE}{path}",
                params={**(params or {}), "apiKey": self.api_key},
            )
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Odds-API.io returned HTTP {error.response.status_code} for {path}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Odds-API.io network error for {path}: {type(error).__name__}") from None

    @staticmethod
    def _payload(response: httpx.Response):
        try:
            payload = response.json()
        except ValueError:
            raise RuntimeError("Odds-API.io returned invalid JSON") from None
        return payload.get("data", payload) if isinstance(payload, dict) else payload

    def _remember(self, event: dict, sport: str | None = None) -> dict:
        event_id = str(event.get("id") or event.get("eventId"))
        cached = self.events.get(event_id, {})
        merged = {**cached, **{key: value for key, value in event.items() if value is not None}}
        if sport and not merged.get("sport"):
            merged["sport"] = sport
        self.events[event_id] = merged
        return merged

    async def _load_events(self, client: httpx.AsyncClient, sport: str) -> list[dict]:
        events: list[dict] = []
        skip = 0
        while len(events) < self.max_events:
            response = await self._get(client, "/events", params={"sport": sport, "limit": 500, "skip": skip})
            page = self._payload(response)
            if not isinstance(page, list):
                raise RuntimeError("Odds-API.io returned an unexpected events payload")
            for event in page:
                self._remember(event, sport)
            events.extend(page)
            if len(page) < 500:
                break
            skip += len(page)
        return events[: self.max_events]

    async def _selected_bookmakers(self, client: httpx.AsyncClient) -> tuple[str, ...]:
        if self.bookmakers:
            return self.bookmakers
        response = await self._get(client, "/bookmakers/selected")
        payload = self._payload(response)
        if isinstance(payload, dict):
            payload = payload.get("bookmakers", [])
        names = tuple(item.get("name") if isinstance(item, dict) else str(item) for item in payload)
        return tuple(name for name in names if name and name != "None")

    async def fetch_batches(self):
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            bookmakers = await self._selected_bookmakers(client)
            if not bookmakers:
                raise RuntimeError("Odds-API.io has no selected bookmakers")
            for sport in self.sports:
                events = await self._load_events(client, sport)
                event_ids = [str(event["id"]) for event in events]
                for event_chunk in _chunks(event_ids, 10):
                    for bookmaker_chunk in _chunks(list(bookmakers), 30):
                        response = await self._get(client, "/odds/multi", params={
                            "eventIds": ",".join(event_chunk),
                            "bookmakers": ",".join(bookmaker_chunk),
                            "markets": ",".join(self.markets),
                            "includeSeq": "true",
                        })
                        sequence = response.headers.get("X-OddsAPI-Seq")
                        if sequence and sequence.isdigit():
                            self.last_seq = max(self.last_seq, int(sequence))
                        payload = self._payload(response)
                        if not isinstance(payload, list):
                            raise RuntimeError("Odds-API.io returned an unexpected odds payload")
                        for event in payload:
                            event = self._remember(event, sport)
                            for bookmaker, markets in event.get("bookmakers", {}).items():
                                quotes = self.parse_board(event, bookmaker, markets, sport)
                                clear = () if quotes else (Board(self.name, bookmaker, str(event["id"])),)
                                yield QuoteBatch(tuple(quotes), replace_boards=True, clear_boards=clear)

    def _details(self, event: dict, sport: str | None) -> dict:
        event = self._remember(event, sport)
        home = event.get("home") or event.get("home_team")
        away = event.get("away") or event.get("away_team")
        date = event.get("date") or event.get("commence_time")
        if not home or not away or not date:
            raise ValueError(f"Missing event metadata for {event.get('id')}")
        league = event.get("league") or event.get("tournament") or event.get("sport") or sport or "Unknown"
        if isinstance(league, dict):
            league = league.get("name") or league.get("slug") or "Unknown"
        sport_value = event.get("sport") or sport or "unknown"
        if isinstance(sport_value, dict):
            sport_value = sport_value.get("slug") or sport_value.get("name") or "unknown"
        return {
            "id": str(event.get("id") or event.get("eventId")),
            "home": str(home), "away": str(away), "date": date,
            "sport": str(sport_value), "league": str(league),
        }

    @staticmethod
    def _canonical_market(base: str, keys: set[str], sport: str, basis: str | None) -> str | None:
        slug = _slug(base)
        if base in {"ML", "3-Way Result"}:
            soccer_like = sport.casefold() in {"football", "soccer", "futsal", "beach-soccer", "handball"}
            return "moneyline_3way" if base == "3-Way Result" or soccer_like or "draw" in keys else "moneyline_2way"
        if base == "Draw No Bet":
            return "draw_no_bet"
        if base == "Double Chance":
            return "double_chance"
        if base == "European Handicap":
            return "european_handicap"
        if base == "Half Time / Full Time":
            return "ht_ft"
        if base == "Spread":
            return "asian_handicap_rest_of_match" if basis == "rest_of_match" else "asian_handicap"
        if base == "Team Total Home":
            return "team_total_home"
        if base == "Team Total Away":
            return "team_total_away"
        if base == "Totals":
            return "totals"
        if base == "Both Teams To Score":
            return "btts"
        if base == "Odd/Even":
            return "odd_even"
        if base == "First Team To Score":
            return "first_team_to_score"
        if base == "Last Team To Score":
            return "last_team_to_score"
        if base.startswith("Team To Score"):
            return f"team_to_score_{slug.removeprefix('team_to_score_')}"
        if base == "Corners Race":
            return "corners_race"
        if base in {"Corners", "Alternative Corners", "1st Half Corners"}:
            return "corners_3way" if "exactly" in keys else f"totals_{slug}"
        if {"over", "under"} <= keys:
            return f"totals_{slug}"
        if {"yes", "no"} <= keys:
            return f"yes_no_{slug}"
        if {"home", "away", "none"} <= keys:
            return f"team_to_score_{slug}"
        if {"home", "draw", "away"} <= keys:
            return "moneyline_3way"
        if {"home", "away"} <= keys:
            return "moneyline_2way"
        return None

    def parse_board(self, event: dict, bookmaker: str, markets: list[dict], sport: str | None = None) -> list[Quote]:
        details = self._details(event, sport)
        result: list[Quote] = []
        for market in markets:
            base, period = _period(str(market.get("name", "")))
            rows = market.get("odds") or []
            keys = {key for row in rows for key in row}
            canonical = self._canonical_market(base, keys, details["sport"], market.get("basis"))
            if not canonical or not outcomes_for_market(canonical):
                continue
            collected_at = _timestamp(market.get("updatedAt") or event.get("timestamp"))
            for row in rows:
                line_value = row.get("hdp", row.get("point", row.get("line")))
                try:
                    line = Decimal(str(line_value)) if line_value is not None else None
                except InvalidOperation:
                    continue
                if line_required(canonical) and line is None:
                    continue
                if canonical == "ht_ft":
                    price = row.get("home")
                    outcome = _ht_ft_outcome(str(row.get("label", "")))
                    candidates = [("home", price)] if outcome else []
                else:
                    candidates = [(key, value) for key, value in row.items() if key in {
                        "home", "draw", "away", "over", "under", "yes", "no",
                        "none", "neither", "odd", "even", "exactly",
                    }]
                for key, price in candidates:
                    if canonical == "double_chance":
                        outcome = {"home": "home_draw", "draw": "home_away", "away": "draw_away"}.get(key)
                    elif canonical != "ht_ft":
                        outcome = normalize_outcome(key)
                    if outcome not in outcomes_for_market(canonical):
                        continue
                    try:
                        odds = Decimal(str(price))
                        if odds <= 1:
                            continue
                        result.append(Quote(
                            source=self.name,
                            bookmaker=bookmaker,
                            source_event_id=details["id"],
                            sport=details["sport"],
                            league=details["league"],
                            home_team=details["home"],
                            away_team=details["away"],
                            starts_at=_timestamp(details["date"]),
                            market=canonical,
                            outcome=outcome,
                            odds=odds,
                            line=line,
                            period=period,
                            collected_at=collected_at,
                            url=event.get("url"),
                        ))
                    except (InvalidOperation, ValueError):
                        continue
        return result

    async def stream_batches(self):
        params = {
            "apiKey": self.api_key,
            "channels": "odds",
            "markets": ",".join(self.markets),
        }
        if self.sports:
            params["sport"] = ",".join(self.sports[:10])
        if self.status:
            params["status"] = self.status
        if self.last_seq:
            params["lastSeq"] = str(self.last_seq)
        try:
            async with websockets.connect(
                f"{WS_BASE}?{urlencode(params)}",
                ping_interval=30, ping_timeout=10, compression="deflate",
            ) as websocket, httpx.AsyncClient(timeout=20) as client:
                async for raw in websocket:
                    message = json.loads(raw)
                    message_type = message.get("type")
                    sequence = message.get("seq")
                    if isinstance(sequence, int):
                        self.last_seq = max(self.last_seq, sequence)
                    if message_type == "welcome":
                        continue
                    if message_type == "resync_required":
                        async for batch in self.fetch_batches():
                            yield batch
                        break
                    if message_type not in {"created", "updated", "deleted", "no_markets"}:
                        continue
                    board = Board(self.name, str(message.get("bookie")), str(message.get("id")))
                    if message_type in {"deleted", "no_markets"}:
                        yield QuoteBatch((), replace_boards=True, clear_boards=(board,))
                        continue
                    event = self._remember(message)
                    if not (event.get("home") or event.get("home_team")):
                        response = await self._get(client, f"/events/{board.source_event_id}")
                        event = self._remember(self._payload(response))
                    quotes = self.parse_board(event, board.bookmaker, message.get("markets") or [])
                    clear = () if quotes else (board,)
                    yield QuoteBatch(tuple(quotes), replace_boards=True, clear_boards=clear)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Never include the authenticated WebSocket URL in public errors.
            raise RuntimeError(f"Odds-API.io WebSocket disconnected: {type(error).__name__}") from None

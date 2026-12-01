from __future__ import annotations

import asyncio
import re
import unicodedata
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlsplit

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch
from .roobet import _canonical, _outcome

API_URL = "https://velsv-bson-ssb-pr.betsson.fr/services/content/get"
SPORT_CODES = {"FBL": "soccer", "BKB": "basketball", "TNS": "tennis", "HKY": "ice_hockey", "UFB": "american_football", "BOX": "boxing", "MMA": "mixed_martial_arts"}


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(UTC)


def _price(value: str) -> Decimal:
    # latestprices contains previous/current/opening fractional prices.
    current = value.split(",")[1]
    numerator, denominator = current.split("/")
    return Decimal(1) + Decimal(numerator) / Decimal(denominator)


def _slug(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.casefold()).strip("-")


def betsson_event_url(event: dict) -> str | None:
    if event.get("idfosporttype") != "FBL":
        return None
    try:
        match_id = str(event["idfoevent"])
        competition_id = str(event["idfotournament"])
        league = _slug(str(event["tournamentname"]))
        home = _slug(str(event["participantname_home"]))
        away = _slug(str(event["participantname_away"]))
    except (KeyError, TypeError):
        return None
    if not all((league, home, away)) or not re.fullmatch(r"[0-9.]+", match_id) or not competition_id.isdigit():
        return None
    query = urlencode({"competition_id": competition_id, "match_id": match_id})
    return f"https://betsson.fr/fr/competitions/football/{league}/{home}-vs-{away}?{query}"


class BetssonSource:
    name = "betsson"
    bookmaker = "Betsson"
    host = "velsv-bson-ssb-pr.betsson.fr"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.group_ids = settings.betsson_market_group_ids
        self.max_events = settings.betsson_max_events
        self.poll_interval = max(1, settings.betsson_poll_interval_seconds)
        self.stream_autostart = settings.betsson_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._definitions: dict[str, dict] = {}

    async def _post(self, client: httpx.AsyncClient, content: dict):
        try:
            response = await client.post(
                API_URL,
                json={"clientContext": {"language": "FR", "ipAddress": "0.0.0.0"}, "contentId": content},
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"},
            )
            response.raise_for_status()
            if len(response.content) > 5_000_000:
                raise RuntimeError("Betsson payload exceeds 5 MB")
            payload = response.json()
            if self.raw_repository is not None:
                self.raw_repository.save_raw_snapshot(self.name, f"{content['type']}:{content['id']}", payload.get("data", payload))
            return payload.get("data", payload)
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Betsson returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Betsson network error: {type(error).__name__}") from None
        except ValueError:
            raise RuntimeError("Betsson returned invalid JSON") from None

    async def _definitions_for_source(self, client: httpx.AsyncClient) -> None:
        if self._definitions:
            return
        url = "https://api-g-c7818b61-607.sptpub.com/api/v3/descriptions/brand/2186449803775455232/markets/en"
        async with httpx.AsyncClient(headers={"User-Agent": "GoBetCollector/1.0"}, timeout=30) as definitions_client:
            response = await definitions_client.get(url)
            response.raise_for_status()
            self._definitions = response.json()

    def parse_event(self, event: dict, received_at: datetime) -> list[Quote]:
        home = event.get("participantname_home")
        away = event.get("participantname_away")
        if not home or not away:
            return []
        sport = SPORT_CODES.get(event.get("idfosporttype"), str(event.get("idfosporttype", "unknown")).casefold())
        league = event.get("tournamentname") or "Betsson"
        event_url = betsson_event_url(event)
        result: list[Quote] = []
        for market in event.get("markets", []):
            if market.get("idfobolifestate") != "O":
                continue
            reference = str(market.get("externalreference", ""))
            market_id, _, variant = reference.partition("/")
            definition = self._definitions.get(market_id)
            if not definition:
                continue
            canonical = _canonical(definition)
            if not canonical:
                continue
            for selection in market.get("selections", []):
                try:
                    if selection.get("idfobolifestate") != "N":
                        continue
                    outcome = _outcome(canonical, str(selection["externalreference"]))
                    if not outcome:
                        continue
                    odds = _price(selection["latestprices"])
                    if odds <= 1:
                        continue
                    line_value = selection.get("line") or market.get("line")
                    if line_value is None and variant:
                        import re
                        match = re.search(r"(?:total|hcp)=(-?\d+(?:\.\d+)?)", variant)
                        line_value = match.group(1) if match else None
                    line = Decimal(str(line_value)) if line_value is not None else None
                    if canonical in {"totals", "team_total_home", "team_total_away", "asian_handicap"} and line is None:
                        continue
                    result.append(Quote(
                        source=self.name,
                        bookmaker=self.bookmaker,
                        source_event_id=str(event["idfoevent"]),
                        sport=sport,
                        league=league,
                        home_team=home,
                        away_team=away,
                        starts_at=_time(event["tsstart"]),
                        market=canonical,
                        outcome=outcome,
                        odds=odds,
                        line=line,
                        collected_at=received_at,
                        url=event_url,
                    ))
                except (InvalidOperation, ValueError, KeyError):
                    continue
        return result

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(timeout=35, follow_redirects=True, transport=self.transport) as client:
                await self._definitions_for_source(client)
                seen_boards: set[Board] = set()
                for group_id in self.group_ids:
                    payload = await self._post(client, {"type": "eventGroup", "id": group_id})
                    received_at = datetime.now(UTC)
                    for event in payload.get("events", [])[: self.max_events]:
                        event_id = str(event["idfoevent"])
                        board = Board(self.name, self.bookmaker, event_id)
                        seen_boards.add(board)
                        quotes = self.parse_event(event, received_at)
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

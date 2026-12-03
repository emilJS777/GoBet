from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx
import websockets

from ..config import Settings
from ..models import Board, Quote, QuoteBatch


def _price(value) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def wamp_topic(operator_id: str, language: str, now: datetime) -> str:
    """The public upcoming-football topic uses the current UTC day window."""
    day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1) - timedelta(seconds=1)
    return (
        f"/sports/{operator_id}/{language}/next-matches-aggregator-groups-overview-top-bets-by-dates/"
        f"1/{int(day_start.timestamp())}-{int(day_end.timestamp())}/BOTH/16/2875,2876"
    )


def parse_wamp_payload(
    payload: dict,
    received_at: datetime,
    source_name: str,
    bookmaker: str,
    base_url: str,
    match_path: str,
) -> list[Quote]:
    records = payload.get("records")
    if not isinstance(records, list):
        raise RuntimeError("WAMP initial dump has no records")

    matches = {
        str(record.get("id")): record
        for record in records
        if isinstance(record, dict) and record.get("_type") == "MATCH" and record.get("id") is not None
    }
    markets = [
        record for record in records
        if isinstance(record, dict) and record.get("_type") == "MARKET"
    ]
    outcomes = {
        str(record.get("id")): record
        for record in records
        if isinstance(record, dict) and record.get("_type") == "OUTCOME" and record.get("id") is not None
    }
    relations = [
        record for record in records
        if isinstance(record, dict) and record.get("_type") == "MARKET_OUTCOME_RELATION"
    ]
    offers_by_outcome: dict[str, list[dict]] = {}
    for record in records:
        if isinstance(record, dict) and record.get("_type") == "BETTING_OFFER" and record.get("outcomeId") is not None:
            offers_by_outcome.setdefault(str(record["outcomeId"]), []).append(record)

    relations_by_market: dict[str, list[dict]] = {}
    for relation in relations:
        if relation.get("marketId") is not None and relation.get("outcomeId") is not None:
            relations_by_market.setdefault(str(relation["marketId"]), []).append(relation)

    quotes: list[Quote] = []
    for market in markets:
        match = matches.get(str(market.get("eventId")))
        if match is None:
            continue
        try:
            starts_at = datetime.fromtimestamp(int(match["startTime"]) / 1000, UTC)
            home = str(match["homeParticipantName"]).strip()
            away = str(match["awayParticipantName"]).strip()
            match_id = str(match["id"])
            league = str(match.get("parentName") or match.get("categoryName") or "Football").strip()
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if (
            match.get("statusId") != "1"
            or match.get("sportId") != "1"
            or starts_at <= received_at
            or not home
            or not away
            or market.get("displayKey") != "b69_ep3"
            or market.get("eventPartId") != "3"
            or market.get("bettingTypeId") != "69"
            or market.get("numberOfOutcomes") != 3
            or market.get("isComplete") is not True
            or market.get("isClosed") is not False
            or market.get("isAvailable") is not True
            or "2875" not in (market.get("groupIds") or [])
            or market.get("groupKeys") != ["Home_Draw_Away"]
        ):
            continue

        market_relations = relations_by_market.get(str(market.get("id")), [])
        outcome_ids = {str(relation["outcomeId"]) for relation in market_relations}
        if len(market_relations) != 3 or len(outcome_ids) != 3:
            continue
        prices: dict[str, Decimal] = {}
        valid = True
        for outcome_id in outcome_ids:
            outcome = outcomes.get(outcome_id)
            if outcome is None:
                valid = False
                break
            code = outcome.get("headerNameKey")
            if (
                outcome.get("statusId") != "1"
                or outcome.get("eventId") != match_id
                or outcome.get("eventPartId") != "3"
                or code not in {"home", "draw", "away"}
                or code in prices
            ):
                valid = False
                break
            if code == "home" and str(outcome.get("paramParticipantId1")) != str(match.get("homeParticipantId")):
                valid = False
                break
            if code == "away" and str(outcome.get("paramParticipantId1")) != str(match.get("awayParticipantId")):
                valid = False
                break
            offers = [
                offer for offer in offers_by_outcome.get(outcome_id, [])
                if offer.get("statusId") == "1"
                and offer.get("isAvailable") is True
                and offer.get("isLive") is False
                and offer.get("bettingTypeId") == "69"
            ]
            if len(offers) != 1:
                valid = False
                break
            price = _price(offers[0].get("odds"))
            if price is None:
                valid = False
                break
            prices[code] = price
        if not valid or set(prices) != {"home", "draw", "away"}:
            continue
        event_url = f"{base_url}{match_path}/{match_id}"
        quotes.extend(
            Quote(
                source=source_name,
                bookmaker=bookmaker,
                source_event_id=match_id,
                sport="soccer",
                league=league,
                home_team=home,
                away_team=away,
                starts_at=starts_at,
                market="moneyline_3way",
                outcome=outcome,
                odds=odds,
                period="full_time",
                collected_at=received_at,
                url=event_url,
            )
            for outcome, odds in prices.items()
        )
    quotes.sort(key=lambda quote: (quote.starts_at, quote.source_event_id, quote.outcome))
    return quotes


class WampSource:
    name = "wamp"
    bookmaker = "WAMP"
    host = "sportsapi.example.invalid"
    ws_url = "wss://sportsapi.example.invalid/v2"
    realm = "example.invalid"
    operator_id = "0"
    language = "en"
    base_url = "https://example.invalid"
    ws_origin = "https://example.invalid"
    page_url = "https://example.invalid/sports"
    match_path = "/sports/match"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None, connection_factory=None):
        prefix = getattr(self, "settings_prefix", self.name.replace("-", "_"))
        self.max_events = getattr(settings, f"{prefix}_max_events")
        self.poll_interval = max(1, getattr(settings, f"{prefix}_poll_interval_seconds"))
        self.stream_autostart = getattr(settings, f"{prefix}_stream_enabled")
        self.transport = transport
        self.raw_repository = raw_repository
        self.connection_factory = connection_factory
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._robots_checked = False

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get(f"{self.base_url}/robots.txt")
        if response.status_code == 404:
            self._robots_checked = True
            return
        if response.status_code != 200:
            raise RuntimeError(f"{self.bookmaker} robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", self.page_url):
            raise RuntimeError(f"{self.bookmaker} robots.txt disallows sports collection")
        self._robots_checked = True

    async def _get_payload(self) -> dict:
        topic = wamp_topic(self.operator_id, self.language, datetime.now(UTC))
        connect = self.connection_factory or websockets.connect
        try:
            async with connect(
                self.ws_url,
                origin=self.ws_origin,
                user_agent_header="GoBetCollector/1.0",
                open_timeout=35,
                close_timeout=5,
                ping_interval=None,
            ) as socket:
                await socket.send(json.dumps([1, self.realm, {"roles": {"caller": {}, "subscriber": {}}}]))
                welcome = json.loads(await asyncio.wait_for(socket.recv(), 35))
                if not isinstance(welcome, list) or not welcome or welcome[0] != 2:
                    raise RuntimeError(f"{self.bookmaker} WAMP handshake failed")
                subscribe_id = 16
                call_id = 17
                await socket.send(json.dumps([64, subscribe_id, {}, topic]))
                for _ in range(8):
                    subscribed = json.loads(await asyncio.wait_for(socket.recv(), 35))
                    if isinstance(subscribed, list) and subscribed and subscribed[0] == 8:
                        raise RuntimeError(f"{self.bookmaker} WAMP subscription rejected")
                    if isinstance(subscribed, list) and len(subscribed) > 1 and subscribed[0] == 65 and subscribed[1] == subscribe_id:
                        break
                else:
                    raise RuntimeError(f"{self.bookmaker} WAMP subscription was not confirmed")
                await socket.send(json.dumps([48, call_id, {}, "/sports#initialDump", [], {"topic": topic}]))
                for _ in range(80):
                    raw = await asyncio.wait_for(socket.recv(), 45)
                    if len(raw) > 5_000_000:
                        raise RuntimeError(f"{self.bookmaker} WAMP payload exceeds 5 MB")
                    message = json.loads(raw)
                    if not isinstance(message, list) or not message:
                        continue
                    if message[0] == 8:
                        raise RuntimeError(f"{self.bookmaker} WAMP request rejected")
                    if message[0] != 50 or len(message) < 5 or message[1] != call_id:
                        continue
                    payload = message[4] if len(message) > 4 and message[4] else message[3][0]
                    if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
                        raise RuntimeError(f"{self.bookmaker} WAMP initial dump is invalid")
                    if self.raw_repository is not None:
                        self.raw_repository.save_raw_snapshot(self.name, "wamp:next-matches", payload)
                    return payload
                raise RuntimeError(f"{self.bookmaker} WAMP initial dump was not returned")
        except RuntimeError:
            raise
        except (TimeoutError, ValueError, TypeError, IndexError, websockets.WebSocketException) as error:
            raise RuntimeError(f"{self.bookmaker} WAMP error: {type(error).__name__}") from None

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=35,
                follow_redirects=True,
                transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "text/plain"},
            ) as client:
                await self._check_robots(client)
            payload = await self._get_payload()
            received_at = datetime.now(UTC)
            quotes = parse_wamp_payload(
                payload,
                received_at,
                self.name,
                self.bookmaker,
                self.base_url,
                self.match_path,
            )
            grouped: dict[str, list[Quote]] = {}
            for quote in quotes:
                grouped.setdefault(quote.source_event_id, []).append(quote)
            selected = sorted(grouped.values(), key=lambda items: (items[0].starts_at, items[0].source_event_id))[: self.max_events]
            seen_boards: set[Board] = set()
            for items in selected:
                board = Board(self.name, self.bookmaker, items[0].source_event_id)
                seen_boards.add(board)
                yield QuoteBatch(tuple(items), replace_boards=True)
            for board in self._active_boards - seen_boards:
                yield QuoteBatch((), replace_boards=True, clear_boards=(board,))
            self._active_boards = seen_boards

    async def fetch(self) -> list[Quote]:
        return [quote async for batch in self.fetch_batches() for quote in batch.quotes]

    async def stream_batches(self):
        # One finite poll lets sources sharing a host alternate fairly.
        async for batch in self.fetch_batches():
            yield batch
        await asyncio.sleep(self.poll_interval)


class BetGoodwinSource(WampSource):
    name = "betgoodwin"
    bookmaker = "BetGoodwin"
    host = "sportsapi.betgoodwin.co.uk"
    ws_url = "wss://sportsapi.betgoodwin.co.uk/v2"
    realm = "www.betgoodwin.co.uk"
    operator_id = "4124"
    language = "en"
    base_url = "https://www.betgoodwin.co.uk"
    ws_origin = "https://www.betgoodwin.co.uk"
    page_url = "https://www.betgoodwin.co.uk/en/sport"
    match_path = "/en/sport/match"


class BetcenterSource(WampSource):
    name = "betcenter"
    bookmaker = "Betcenter"
    host = "sportsapi.betcenter.be"
    ws_url = "wss://sportsapi.betcenter.be/v2"
    realm = "www.betcenter.be"
    operator_id = "4603"
    language = "nl"
    base_url = "https://www.betcenter.be"
    ws_origin = "https://betcenter.be"
    page_url = "https://www.betcenter.be/sports"
    match_path = "/sports/match"

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://www.winamax.fr"
UOF_URL = "https://sports-eu-west-3.winamax.fr/uof-sports-server/socket.io/"
ROBOTS_URL = f"{BASE_URL}/robots.txt"
PAGE_URL = f"{BASE_URL}/paris-sportifs"
UOF_PARAMS = {"language": "FR", "version": "3.76.1", "embed": "false", "EIO": "3", "transport": "polling"}


def _price(value) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def _engine_packet(text: str) -> str:
    match = re.match(r"(\d+):", text)
    if match is None:
        raise RuntimeError("Winamax returned an invalid Engine.IO packet")
    size = int(match.group(1))
    packet = text[match.end(): match.end() + size]
    if len(packet) != size:
        raise RuntimeError("Winamax returned a truncated Engine.IO packet")
    return packet


def parse_winamax_event(match: dict, payload: dict, received_at: datetime) -> list[Quote]:
    try:
        if match.get("sportId") != 1 or match.get("status") != "PREMATCH" or match.get("available") is not True:
            return []
        event_id = str(match["matchId"])
        home = str(match["competitor1Name"])
        away = str(match["competitor2Name"])
        starts_at = datetime.fromtimestamp(int(match["matchStart"]), UTC)
        bet = payload["bets"][str(match["mainBetId"])]
    except (KeyError, TypeError, ValueError, OverflowError):
        return []
    if not home or not away or starts_at <= received_at:
        return []
    if (
        bet.get("matchId") != match.get("matchId") or bet.get("marketId") != 1
        or bet.get("template") != "3way" or bet.get("available") is not True
        or bet.get("betTypeIsLive") is not False or bet.get("specialBetValue") != "type=prematch"
        or len(bet.get("outcomes", [])) != 3
    ):
        return []
    prices: dict[str, Decimal] = {}
    for outcome_id in bet["outcomes"]:
        outcome_data = payload.get("outcomes", {}).get(str(outcome_id), {})
        code = {"1": "home", "x": "draw", "2": "away"}.get(outcome_data.get("code"))
        if code is None or code in prices or outcome_data.get("available") is not True:
            return []
        odds = _price(payload.get("odds", {}).get(str(outcome_id)))
        if odds is None:
            return []
        prices[code] = odds
    if set(prices) != {"home", "draw", "away"}:
        return []
    league = str((payload.get("tournaments") or {}).get(str(match.get("tournamentId")), {}).get("tournamentName") or "Football")
    event_url = f"{BASE_URL}/paris-sportifs/match/{event_id}"
    return [Quote(
        source="winamax", bookmaker="Winamax", source_event_id=event_id,
        sport="soccer", league=league, home_team=home, away_team=away,
        starts_at=starts_at, market="moneyline_3way", outcome=outcome, odds=odds,
        period="full_time", collected_at=received_at, url=event_url,
    ) for outcome, odds in prices.items()]


class WinamaxSource:
    name = "winamax"
    bookmaker = "Winamax"
    host = "sports-eu-west-3.winamax.fr"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.winamax_max_events
        self.poll_interval = max(1, settings.winamax_poll_interval_seconds)
        self.stream_autostart = settings.winamax_stream_enabled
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
            raise RuntimeError(f"Winamax robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", PAGE_URL):
            raise RuntimeError("Winamax robots.txt disallows sports collection")
        self._robots_checked = True

    async def _get_uof_payload(self, client: httpx.AsyncClient) -> dict:
        try:
            handshake = await client.get(UOF_URL, params=UOF_PARAMS)
            handshake.raise_for_status()
            if len(handshake.content) > 64_000:
                raise RuntimeError("Winamax handshake exceeds 64 KB")
            packet = _engine_packet(handshake.text)
            if not packet.startswith("0"):
                raise RuntimeError("Winamax returned an invalid Socket.IO handshake")
            sid = json.loads(packet[1:])["sid"]
            if not isinstance(sid, str) or not sid:
                raise TypeError
            params = dict(UOF_PARAMS, sid=sid)
            opened = await client.get(UOF_URL, params=params)
            opened.raise_for_status()
            if _engine_packet(opened.text) != "40":
                raise RuntimeError("Winamax Socket.IO connection was not opened")
            subscribe_packet = '42["m",{"route":"home"}]'
            subscribed = await client.post(
                UOF_URL, params=params, content=f"{len(subscribe_packet)}:{subscribe_packet}",
                headers={"Content-Type": "text/plain;charset=UTF-8"},
            )
            subscribed.raise_for_status()
            response = await client.get(UOF_URL, params=params)
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Winamax returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Winamax network error: {type(error).__name__}") from None
        except (ValueError, KeyError, TypeError):
            raise RuntimeError("Winamax returned an invalid UOF handshake") from None
        if len(response.content) > 8_000_000:
            raise RuntimeError("Winamax UOF payload exceeds 8 MB")
        packet = _engine_packet(response.text)
        if not packet.startswith("42"):
            raise RuntimeError("Winamax returned an unexpected UOF packet")
        try:
            message = json.loads(packet[2:])
            if not isinstance(message, list) or len(message) != 2 or message[0] != "m" or not isinstance(message[1], dict):
                raise TypeError
            payload = message[1]
            for key in ("matches", "bets", "outcomes", "odds"):
                if not isinstance(payload.get(key), dict):
                    raise TypeError
        except (ValueError, TypeError):
            raise RuntimeError("Winamax returned an invalid UOF home payload") from None
        return payload

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=45, follow_redirects=True, transport=self.transport,
                headers={
                    "User-Agent": "GoBetCollector/1.0", "Accept": "*/*",
                    "Origin": BASE_URL, "Referer": f"{BASE_URL}/",
                },
            ) as client:
                await self._check_robots(client)
                payload = await self._get_uof_payload(client)
                if self.raw_repository is not None:
                    self.raw_repository.save_raw_snapshot(self.name, "uof:home:polling", payload)
            received_at = datetime.now(UTC)
            matches = [match for match in payload["matches"].values() if isinstance(match, dict) and match.get("sportId") == 1 and match.get("status") == "PREMATCH"]
            matches.sort(key=lambda item: int(item.get("matchStart") or 0))
            seen_boards: set[Board] = set()
            for match in matches[: self.max_events]:
                event_id = str(match.get("matchId") or "")
                if not event_id:
                    continue
                board = Board(self.name, self.bookmaker, event_id)
                seen_boards.add(board)
                quotes = parse_winamax_event(match, payload, received_at)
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

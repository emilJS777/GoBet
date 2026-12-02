from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx
import websockets

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://www.daznbet.fr"
PAGE_URL = f"{BASE_URL}/"
ROBOTS_URL = f"{BASE_URL}/robots.txt"
WS_URL = "wss://swarm-2.vbet.fr/"


def _price(value) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def daznbet_games(payload: dict) -> list[tuple[dict, dict, dict]]:
    result = []
    data = payload.get("data", {}).get("data", {})
    for region in data.get("region", {}).values():
        if not isinstance(region, dict):
            continue
        for competition in region.get("competition", {}).values():
            if not isinstance(competition, dict):
                continue
            for game in competition.get("game", {}).values():
                if isinstance(game, dict) and "team1_name" in game and "start_ts" in game:
                    result.append((region, competition, game))
    return result


def parse_daznbet_game(
    region: dict, competition: dict, game: dict, received_at: datetime,
    source_name: str = "daznbet", bookmaker: str = "DAZN Bet",
    base_url: str = BASE_URL, prematch_path: str = "/sports/match",
) -> list[Quote]:
    try:
        if game.get("sport_alias") != "Soccer" or game.get("is_live") != 0 or game.get("is_blocked") != 0:
            return []
        event_id = str(game["id"])
        home = str(game["team1_name"]).strip()
        away = str(game["team2_name"]).strip()
        starts_at = datetime.fromtimestamp(int(game["start_ts"]), UTC)
        competition_id = str(competition["id"])
        league = str(competition["name"]).strip()
        region_alias = str(game.get("region_alias") or region.get("alias") or "")
    except (KeyError, TypeError, ValueError, OverflowError):
        return []
    if not home or not away or not league or starts_at <= received_at or not re.fullmatch(r"[A-Za-z0-9_-]+", region_alias):
        return []
    matching = [market for market in game.get("market", {}).values() if market.get("type") == "P1XP2"]
    if len(matching) != 1:
        return []
    market = matching[0]
    prices: dict[str, Decimal] = {}
    for outcome in market.get("event", {}).values():
        code = {"P1": "home", "X": "draw", "P2": "away"}.get(outcome.get("type"))
        price = _price(outcome.get("price"))
        if code is None or code in prices or price is None:
            return []
        if code == "home" and str(outcome.get("name", "")).strip().casefold() != home.casefold():
            return []
        if code == "away" and str(outcome.get("name", "")).strip().casefold() != away.casefold():
            return []
        prices[code] = price
    if set(prices) != {"home", "draw", "away"}:
        return []
    event_url = f"{base_url}{prematch_path}/Soccer/{region_alias}/{competition_id}/{event_id}"
    return [Quote(
        source=source_name, bookmaker=bookmaker, source_event_id=event_id,
        sport="soccer", league=league, home_team=home, away_team=away,
        starts_at=starts_at, market="moneyline_3way", outcome=outcome, odds=odds,
        period="full_time", collected_at=received_at, url=event_url,
    ) for outcome, odds in prices.items()]


class DAZNBetSource:
    name = "daznbet"
    bookmaker = "DAZN Bet"
    host = "swarm-2.vbet.fr"
    is_demo = False
    snapshot_mode = "delta"
    base_url = BASE_URL
    page_url = PAGE_URL
    robots_url = ROBOTS_URL
    site_id = "18766873"
    prematch_path = "/sports/match"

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
        response = await client.get(self.robots_url)
        if response.status_code != 200:
            raise RuntimeError(f"DAZN Bet robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", self.page_url):
            raise RuntimeError("DAZN Bet robots.txt disallows sports collection")
        self._robots_checked = True

    async def _get_payload(self) -> dict:
        connect = self.connection_factory or websockets.connect
        try:
            async with connect(
                WS_URL, origin=self.base_url, user_agent_header="GoBetCollector/1.0",
                open_timeout=35, close_timeout=5, ping_interval=None,
            ) as socket:
                session_rid = "gobet-session"
                await socket.send(json.dumps({
                    "command": "request_session",
                    "params": {"language": "fra", "site_id": self.site_id, "source": 42, "is_wrap_app": False},
                    "rid": session_rid,
                }))
                session = json.loads(await asyncio.wait_for(socket.recv(), 40))
                if session.get("rid") != session_rid or session.get("code") != 0 or not session.get("data", {}).get("sid"):
                    raise RuntimeError(f"{self.bookmaker} rejected the public Swarm session")
                request_rid = "gobet-soccer-promoted"
                await socket.send(json.dumps({
                    "command": "get",
                    "params": {
                        "source": "betting",
                        "what": {
                            "region": ["id", "name", "alias", "order"],
                            "competition": ["id", "name", "order"],
                            "game": ["sport_alias", "market", "id", "region_alias", "team1_name", "team2_name", "markets_count", "info", "start_ts", "is_live", "type", "team1_id", "team2_id", "is_stat_available", "favorite_order", "is_blocked", "#region:name", "#sport:type", "express_min_len"],
                            "market": ["event", "name", "type", "marketType", "express_id", "id", "main_order", "col_count", "available_for_betbuilder"],
                            "event": ["price", "type", "id", "name", "base", "order", "type_1", "type_id"],
                        },
                        "where": {
                            "game": {"type": {"@in": [0, 1, 2]}, "promoted": True},
                            "market": {"type": {"@in": ["P1P2", "W1W2", "P1XP2", "W1XW2", "MatchWinner", "MatchResult", "MatchWinner3Way", "MoneyLine"]}},
                            "sport": {"alias": "Soccer"},
                        },
                        "subscribe": False,
                    },
                    "rid": request_rid,
                }))
                for _ in range(8):
                    raw = await asyncio.wait_for(socket.recv(), 45)
                    if len(raw) > 5_000_000:
                        raise RuntimeError("DAZN Bet payload exceeds 5 MB")
                    payload = json.loads(raw)
                    if payload.get("rid") == request_rid:
                        if payload.get("code") != 0:
                            raise RuntimeError(f"{self.bookmaker} returned a Swarm query error")
                        daznbet_games(payload)  # Validate the expected outer shape before replacing boards.
                        if not isinstance(payload.get("data", {}).get("data", {}).get("region"), dict):
                            raise TypeError
                        return payload
                raise RuntimeError(f"{self.bookmaker} did not return the requested soccer payload")
        except RuntimeError:
            raise
        except (TimeoutError, ValueError, TypeError, websockets.WebSocketException) as error:
            raise RuntimeError(f"{self.bookmaker} Swarm error: {type(error).__name__}") from None

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=35, follow_redirects=True, transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "text/plain"},
            ) as client:
                await self._check_robots(client)
            payload = await self._get_payload()
            if self.raw_repository is not None:
                self.raw_repository.save_raw_snapshot(self.name, "swarm:promoted-soccer", payload)
            received_at = datetime.now(UTC)
            games = daznbet_games(payload)
            games.sort(key=lambda item: int(item[2].get("start_ts") or 0))
            seen_boards: set[Board] = set()
            for region, competition, game in games[: self.max_events]:
                event_id = str(game.get("id") or "")
                if not event_id:
                    continue
                board = Board(self.name, self.bookmaker, event_id)
                seen_boards.add(board)
                quotes = parse_daznbet_game(
                    region, competition, game, received_at,
                    source_name=self.name, bookmaker=self.bookmaker,
                    base_url=self.base_url, prematch_path=self.prematch_path,
                )
                yield QuoteBatch(tuple(quotes), replace_boards=True, clear_boards=() if quotes else (board,))
            for board in self._active_boards - seen_boards:
                yield QuoteBatch((), replace_boards=True, clear_boards=(board,))
            self._active_boards = seen_boards

    async def fetch(self) -> list[Quote]:
        return [quote async for batch in self.fetch_batches() for quote in batch.quotes]

    async def stream_batches(self):
        # ScannerService holds the per-host lock while consuming this generator.
        # Finish after one poll so Vbet and DAZN Bet can alternate on the shared
        # Swarm host instead of the first brand blocking the other forever.
        async for batch in self.fetch_batches():
            yield batch
        await asyncio.sleep(self.poll_interval)


class VbetSource(DAZNBetSource):
    name = "vbet"
    bookmaker = "Vbet"
    base_url = "https://www.vbet.fr"
    page_url = "https://www.vbet.fr/"
    robots_url = "https://www.vbet.fr/robots.txt"
    site_id = "277"
    prematch_path = "/paris-sportifs/match"

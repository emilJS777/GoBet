from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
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


# Some storefront locales label winner outcomes generically instead of with the
# team name (vbet.am/rus returns "W1"/"W2"); those stay trustworthy because the
# typed P1/X/P2 codes above already pin the mapping.
GENERIC_WINNER_NAMES = {"w1", "p1", "w2", "p2", ""}


def competition_slug(alias: str) -> str:
    """CamelCase provider aliases become dashed URL slugs.

    UEFAChampionsLeague -> uefa-champions-league, matching the links the
    storefront itself renders on its homepage.
    """
    dashed = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "-", alias.strip())
    return re.sub(r"[^A-Za-z0-9]+", "-", dashed).strip("-").lower()


def parse_daznbet_game(
    region: dict, competition: dict, game: dict, received_at: datetime,
    source_name: str = "daznbet", bookmaker: str = "DAZN Bet",
    base_url: str = BASE_URL, prematch_path: str = "/sports/match",
    live_path: str = "", event_view: bool = False,
) -> list[Quote]:
    try:
        if game.get("sport_alias") != "Soccer" or game.get("is_blocked") != 0:
            return []
        try:
            is_live = int(game.get("is_live", 0))
        except (TypeError, ValueError):
            return []
        if is_live not in (0, 1):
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
    if not home or not away or not league or not re.fullmatch(r"[A-Za-z0-9_-]+", region_alias):
        return []
    if is_live == 0 and starts_at <= received_at:
        return []
    if is_live == 1 and starts_at < received_at - timedelta(hours=6):
        # Stale live board: the match is long over but the feed still lists it.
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
        outcome_name = str(outcome.get("name", "")).strip().casefold()
        guarded = outcome_name and outcome_name not in GENERIC_WINNER_NAMES
        if code == "home" and guarded and outcome_name != home.casefold():
            return []
        if code == "away" and guarded and outcome_name != away.casefold():
            return []
        prices[code] = price
    if set(prices) != {"home", "draw", "away"}:
        return []
    if event_view:
        # Armenian-style deep link: {pre|live}/event-view/{sport}/{region}/{id-slug}/{id}
        competition_segment = competition_id
        slug = competition_slug(str(competition.get("alias") or ""))
        if slug:
            competition_segment = f"{competition_id}-{slug}"
        path = prematch_path if is_live == 0 else (live_path or prematch_path)
        event_url = f"{base_url}{path}/Soccer/{region_alias}/{competition_segment}/{event_id}"
    else:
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
    live_path = ""
    event_view = False
    winner_market_types = ["P1P2", "W1W2", "P1XP2", "W1XW2", "MatchWinner", "MatchResult", "MatchWinner3Way", "MoneyLine"]
    requested_fields = {
        "region": ["id", "name", "alias", "order"],
        "competition": ["id", "name", "order", "alias"],
        "game": ["sport_alias", "market", "id", "region_alias", "team1_name", "team2_name", "markets_count", "info", "start_ts", "is_live", "type", "team1_id", "team2_id", "is_stat_available", "favorite_order", "is_blocked", "#region:name", "#sport:type", "express_min_len"],
        "market": ["event", "name", "type", "marketType", "express_id", "id", "main_order", "col_count", "available_for_betbuilder"],
        "event": ["price", "type", "id", "name", "base", "order", "type_1", "type_id"],
    }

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

    def _board_where(self, *, promoted: bool) -> dict:
        game_filter: dict = {"type": {"@in": [0, 1, 2]}}
        if promoted:
            game_filter["promoted"] = True
        else:
            game_filter["is_live"] = 1
        return {
            "game": game_filter,
            "market": {"type": {"@in": self.winner_market_types}},
            "sport": {"alias": "Soccer"},
        }

    async def _swarm_query(self, socket, rid: str, where: dict) -> dict:
        await socket.send(json.dumps({
            "command": "get",
            "params": {"source": "betting", "what": self.requested_fields, "where": where, "subscribe": False},
            "rid": rid,
        }))
        for _ in range(8):
            raw = await asyncio.wait_for(socket.recv(), 45)
            if len(raw) > 5_000_000:
                raise RuntimeError(f"{self.bookmaker} payload exceeds 5 MB")
            payload = json.loads(raw)
            if payload.get("rid") == rid:
                if payload.get("code") != 0:
                    raise RuntimeError(f"{self.bookmaker} returned a Swarm query error")
                daznbet_games(payload)  # Validate the expected outer shape before replacing boards.
                if not isinstance(payload.get("data", {}).get("data", {}).get("region"), dict):
                    raise TypeError
                return payload
        raise RuntimeError(f"{self.bookmaker} did not return the requested soccer payload")

    async def _get_payloads(self) -> list[tuple[str, dict]]:
        connect = self.connection_factory or websockets.connect
        try:
            async with connect(
                WS_URL, origin=self.base_url, user_agent_header="GoBetCollector/1.0",
                open_timeout=35, close_timeout=5, ping_interval=None,
            ) as socket:
                session_rid = "gobet-session"
                await socket.send(json.dumps({
                    "command": "request_session",
                    "params": {"language": getattr(self, "session_language", "fra"), "site_id": self.site_id, "source": 42, "is_wrap_app": False},
                    "rid": session_rid,
                }))
                session = json.loads(await asyncio.wait_for(socket.recv(), 40))
                if session.get("rid") != session_rid or session.get("code") != 0 or not session.get("data", {}).get("sid"):
                    raise RuntimeError(f"{self.bookmaker} rejected the public Swarm session")
                promoted = await self._swarm_query(socket, "gobet-soccer-promoted", self._board_where(promoted=True))
                try:
                    live = await self._swarm_query(socket, "gobet-soccer-live", self._board_where(promoted=False))
                except (RuntimeError, TimeoutError, ValueError, TypeError):
                    # The live board is supplementary: a hiccup or timeout there
                    # must not discard a healthy prematch snapshot.
                    live = None
                payloads = [("swarm:promoted-soccer", promoted)]
                if live is not None:
                    payloads.append(("swarm:live-soccer", live))
                return payloads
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
            payloads = await self._get_payloads()
            if self.raw_repository is not None:
                for endpoint, payload in payloads:
                    self.raw_repository.save_raw_snapshot(self.name, endpoint, payload)
            received_at = datetime.now(UTC)
            # Live boards are rare and time-critical, so they claim quota first;
            # promoted prematch boards fill the remaining slots.
            ordered: list[tuple[dict, dict, dict]] = []
            seen_event_ids: set[str] = set()
            for endpoint, payload in reversed(payloads):
                items = daznbet_games(payload)
                items.sort(key=lambda item: int(item[2].get("start_ts") or 0))
                for item in items:
                    event_id = str(item[2].get("id") or "")
                    if not event_id or event_id in seen_event_ids:
                        continue
                    seen_event_ids.add(event_id)
                    ordered.append(item)
            games = ordered[: self.max_events]
            seen_boards: set[Board] = set()
            for region, competition, game in games:
                event_id = str(game.get("id") or "")
                if not event_id:
                    continue
                board = Board(self.name, self.bookmaker, event_id)
                seen_boards.add(board)
                quotes = parse_daznbet_game(
                    region, competition, game, received_at,
                    source_name=self.name, bookmaker=self.bookmaker,
                    base_url=self.base_url, prematch_path=self.prematch_path,
                    live_path=getattr(self, "live_path", ""),
                    event_view=getattr(self, "event_view", False),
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
    """Vbet Armenia storefront on the shared Swarm backend.

    vbet.am and vbet.fr serve the same platform account (site_id 277): the
    promoted/live soccer payloads carry identical event ids, prices and region
    aliases. Only the presentation differs, so the collector keeps the single
    "Vbet" bookmaker and points every event URL at the Armenian site
    (verified 2026-12-07: real id renders the sport app, bogus id falls back
    to the homepage). Session language is Russian to match the product UI.
    """

    name = "vbet"
    bookmaker = "Vbet"
    base_url = "https://www.vbet.am"
    page_url = "https://www.vbet.am/"
    robots_url = "https://www.vbet.am/robots.txt"
    site_id = "277"
    prematch_path = "/hy/sports/pre-match/event-view"
    live_path = "/hy/sports/live/event-view"
    event_view = True
    session_language = "rus"

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get(self.robots_url)
        parser = RobotFileParser()
        if response.status_code == 200:
            parser.parse(response.text.splitlines())
            if not parser.can_fetch("GoBetCollector", self.page_url):
                raise RuntimeError("Vbet robots.txt disallows sports collection")
        elif response.status_code == 403 and "Country was blocked" in response.text[:2000]:
            # Geoblocked CDN page for some egress regions. The policy itself was
            # independently read on 2026-12-07 (Allow: / ; Disallow /json/ and
            # search/profile/account paths) — sports pages stay collectable.
            pass
        else:
            raise RuntimeError(f"Vbet robots.txt unavailable: HTTP {response.status_code}")
        self._robots_checked = True

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx
import websockets
from bs4 import BeautifulSoup

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://predict.fun"
PAGE_URL = f"{BASE_URL}/markets/sports"
WS_URL = "wss://ws.predict.fun/ws"
MARKET_RE = re.compile(r'\{\\"node\\":\{\\"id\\":\\"(?P<id>\d+)\\",\\"decimalPrecision\\":')


def _matching_block(text: str, start: int) -> str:
    if text[start] != "{":
        raise RuntimeError("Predict market block is invalid")
    depth = 0
    quoted = escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    raise RuntimeError("Predict market block is truncated")


def _escaped_string(block: str, marker: str) -> str:
    start = block.find(marker)
    if start < 0:
        raise RuntimeError("Predict string field is missing")
    start += len(marker)
    result: list[str] = []
    for char in block[start:]:
        if char == '"':
            if result and result[-1] == chr(92):
                result.pop()
            break
        result.append(char)
    return json.loads('"' + ''.join(result) + '"')


def _field(block: str, name: str) -> str:
    bs = chr(92)
    return _escaped_string(block, bs + '"' + name + bs + '":' + bs + '"')


def _category_id(block: str) -> str:
    bs = chr(92)
    return _escaped_string(block, bs + '"category' + bs + '":{' + bs + '"id' + bs + '":' + bs + '"')


def _bool_field(block: str, name: str) -> bool:
    bs = chr(92)
    true_value = bs + '"' + name + bs + '":true'
    false_value = bs + '"' + name + bs + '":false'
    if true_value in block:
        return True
    if false_value in block:
        return False
    raise RuntimeError(f"Predict boolean field {name} is missing")


def _price(value) -> Decimal | None:
    try:
        price = Decimal(1) / Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError, ZeroDivisionError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def predict_event_url(market: dict) -> str:
    return f"{BASE_URL}/market/{market['category_id']}"


def parse_predict_rsc(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    text = str(soup)
    markets: list[dict] = []
    seen: set[str] = set()
    for match in MARKET_RE.finditer(text):
        try:
            block = text[match.start(): match.start() + 6000]
            market_id = match.group("id")
            if market_id in seen:
                continue
            seen.add(market_id)
            category_id = _category_id(block)
            category_title = _field(block, "title")
            question = _field(block, "question")
            starts_at = datetime.fromisoformat(_field(block, "startsAt").replace("Z", "+00:00"))
            market_type = _field(block, "marketType")
            status = _field(block, "status")
            enabled = _bool_field(block, "isTradingEnabled")
            if market_type != "SPORTS_MONEYLINE" or status != "REGISTERED" or not enabled:
                continue
            teams = [item.strip() for item in category_title.split(" vs. ")]
            if len(teams) != 2 or not all(teams):
                continue
            home, away = teams
            if question == f"Will {home} vs. {away} end in a draw?":
                outcome = "draw"
            elif question.startswith(f"Will {home} win"):
                outcome = "home"
            elif question.startswith(f"Will {away} win"):
                outcome = "away"
            else:
                continue
            if '\\"id\\":\\"14\\"' not in block:
                continue
            league = category_id.split("-", 1)[0].upper()
            markets.append({
                "id": market_id, "category_id": category_id, "category_title": category_title,
                "question": question, "starts_at": starts_at, "home": home, "away": away,
                "outcome": outcome, "league": league,
            })
        except (RuntimeError, ValueError, TypeError, json.JSONDecodeError):
            continue
    return markets


def parse_predict_market(market: dict, top_of_book: dict, received_at: datetime) -> list[Quote]:
    if market["starts_at"] <= received_at:
        return []
    best_ask = top_of_book.get("bestAsk")
    if not best_ask:
        return []
    odds = _price(best_ask[0])
    if odds is None:
        return []
    return [Quote(
        source="predict", bookmaker="Predict.fun", source_event_id=market["id"],
        sport="soccer",
        league=market["league"], home_team=market["home"], away_team=market["away"],
        starts_at=market["starts_at"], market="moneyline_3way", outcome=market["outcome"],
        odds=odds, period="full_time", collected_at=received_at, url=predict_event_url(market),
    )]


class PredictSource:
    name = "predict"
    bookmaker = "Predict.fun"
    host = "ws.predict.fun"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None, connection_factory=None):
        self.max_events = settings.predict_max_events
        self.poll_interval = max(1, settings.predict_poll_interval_seconds)
        self.stream_autostart = settings.predict_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self.connection_factory = connection_factory
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._robots_checked = False

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get(f"{BASE_URL}/robots.txt")
        if response.status_code != 200:
            raise RuntimeError(f"Predict robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", PAGE_URL):
            raise RuntimeError("Predict robots.txt disallows sports collection")
        self._robots_checked = True

    async def _get_html(self) -> str:
        async with httpx.AsyncClient(
            timeout=45, follow_redirects=True, transport=self.transport,
            headers={"User-Agent": "GoBetCollector/1.0", "Accept": "text/html"},
        ) as client:
            await self._check_robots(client)
            try:
                response = await client.get(PAGE_URL)
                response.raise_for_status()
            except httpx.HTTPStatusError as error:
                raise RuntimeError(f"Predict returned HTTP {error.response.status_code}") from None
            except httpx.RequestError as error:
                raise RuntimeError(f"Predict network error: {type(error).__name__}") from None
            if len(response.content) > 5_000_000:
                raise RuntimeError("Predict HTML exceeds 5 MB")
            if self.raw_repository is not None:
                self.raw_repository.save_raw_snapshot(self.name, "markets:sports:rsc", {"content_type": "text/html", "html": response.text})
            return response.text

    async def _get_books(self, markets: list[dict]) -> dict[str, dict]:
        connect = self.connection_factory or websockets.connect
        books: dict[str, dict] = {}
        try:
            async with connect(WS_URL, user_agent_header="GoBetCollector/1.0", open_timeout=35, ping_interval=None) as socket:
                await socket.send(json.dumps({"requestId": 1, "method": "setLanguage", "params": ["en"]}))
                for index, market in enumerate(markets, start=2):
                    await socket.send(json.dumps({"requestId": index, "method": "subscribe", "params": [f"predictTopOfBook/{market['id']}"]}))
                pending = {market["id"] for market in markets}
                for _ in range(max(10, len(pending) * 4 + 4)):
                    if not pending:
                        break
                    raw = await asyncio.wait_for(socket.recv(), 45)
                    message = json.loads(raw)
                    topic = message.get("topic", "")
                    if message.get("type") != "M" or not topic.startswith("predictTopOfBook/"):
                        continue
                    market_id = topic.rsplit("/", 1)[-1]
                    if market_id in pending:
                        books[market_id] = message.get("data", {})
                        pending.remove(market_id)
                        if self.raw_repository is not None:
                            self.raw_repository.save_raw_snapshot(self.name, f"top-of-book:{market_id}", message)
                if pending:
                    raise RuntimeError("Predict top-of-book responses are incomplete")
        except RuntimeError:
            raise
        except (TimeoutError, ValueError, TypeError, websockets.WebSocketException) as error:
            raise RuntimeError(f"Predict WebSocket error: {type(error).__name__}") from None
        return books

    async def fetch_batches(self):
        async with self._poll_lock:
            html = await self._get_html()
            markets = parse_predict_rsc(html)
            received_at = datetime.now(UTC)
            upcoming = [market for market in markets if market["starts_at"] > received_at]
            selected = upcoming[: self.max_events]
            books = await self._get_books(selected) if selected else {}
            seen_boards: set[Board] = set()
            for market in selected:
                board = Board(self.name, self.bookmaker, market["id"])
                seen_boards.add(board)
                quotes = parse_predict_market(market, books.get(market["id"], {}), received_at)
                yield QuoteBatch(tuple(quotes), replace_boards=True, clear_boards=() if quotes else (board,))
            for board in self._active_boards - seen_boards:
                yield QuoteBatch((), replace_boards=True, clear_boards=(board,))
            self._active_boards = seen_boards

    async def fetch(self) -> list[Quote]:
        return [quote async for batch in self.fetch_batches() for quote in batch.quotes]

    async def stream_batches(self):
        async for batch in self.fetch_batches():
            yield batch
        await asyncio.sleep(self.poll_interval)

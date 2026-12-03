from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch
from .concurrency import as_completed_bounded

BASE_URL = "https://futuur.com"
API_URL = "https://api.futuur.com/v1.5"


def _price(value) -> Decimal | None:
    try:
        price = Decimal(1) / Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError, ZeroDivisionError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def futuur_event_url(question: dict) -> str:
    return f"{BASE_URL}/q/{question['id']}/{question['slug']}"


def parse_futuur_question(question: dict, books: dict[int, dict], received_at: datetime) -> list[Quote]:
    try:
        if (
            question.get("event_type") != "soccer_match" or question.get("status") != "open"
            or question.get("is_wagerable") is not True or question.get("order_book_enabled") is not True
            or question.get("real_currency_available") is not True
        ):
            return []
        starts_at = datetime.fromisoformat(str(question["event_start_date"]).replace("Z", "+00:00"))
        extra = question["event_extra_data"]
        home = str(extra["home_team"])
        away = str(extra["away_team"])
        league = str(question["category"][-1]["title"])
    except (KeyError, TypeError, ValueError):
        return []
    if not home or not away or starts_at <= received_at:
        return []
    prices: dict[str, Decimal] = {}
    for outcome in question.get("outcomes", []):
        if outcome.get("status") != "active" or outcome.get("disabled") is not False:
            return []
        title = str(outcome.get("title"))
        code = "draw" if title.casefold() in {"tie", "draw"} else "home" if title == home else "away" if title == away else None
        book = books.get(outcome.get("id"), {})
        asks = book.get("ask", [])
        if code is None or not asks:
            return []
        ask_prices = []
        for item in asks:
            try:
                ask_prices.append(Decimal(str(item.get("price"))))
            except (InvalidOperation, TypeError, ValueError):
                return []
        best_ask = min(ask_prices, default=None)
        price = _price(best_ask)
        if price is None or code in prices:
            return []
        prices[code] = price
    if set(prices) != {"home", "draw", "away"}:
        return []
    return [Quote(
        source="futuur", bookmaker="Futuur", source_event_id=str(question["id"]),
        sport="soccer", league=league, home_team=home, away_team=away,
        starts_at=starts_at, market="moneyline_3way", outcome=outcome, odds=odds,
        period="full_time", collected_at=received_at, url=futuur_event_url(question),
    ) for outcome, odds in prices.items()]


class FutuurSource:
    name = "futuur"
    bookmaker = "Futuur"
    host = "api.futuur.com"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.futuur_max_events
        self.poll_interval = max(1, settings.futuur_poll_interval_seconds)
        self.stream_autostart = settings.futuur_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()
        self._robots_checked = False

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked:
            return
        response = await client.get(f"{BASE_URL}/robots.txt")
        if response.status_code != 200:
            raise RuntimeError(f"Futuur robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", BASE_URL) or not parser.can_fetch("GoBetCollector", f"{API_URL}/questions/"):
            raise RuntimeError("Futuur robots.txt disallows question collection")
        self._robots_checked = True

    async def _get_json(self, client: httpx.AsyncClient, url: str, params: dict, raw_endpoint: str):
        try:
            response = await client.get(url, params=params)
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Futuur returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Futuur network error: {type(error).__name__}") from None
        if len(response.content) > 5_000_000:
            raise RuntimeError("Futuur payload exceeds 5 MB")
        try:
            payload = response.json()
        except ValueError:
            raise RuntimeError("Futuur returned invalid JSON") from None
        if self.raw_repository is not None:
            self.raw_repository.save_raw_snapshot(self.name, raw_endpoint, payload)
        return payload

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=45, follow_redirects=True, transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "application/json"},
            ) as client:
                await self._check_robots(client)
                payload = await self._get_json(client, f"{API_URL}/questions/", {"ordering": "-relevance", "limit": 50, "currency_mode": "real_money"}, "questions:real-money")
                questions = payload.get("results", [])
                candidates = [q for q in questions if q.get("event_type") == "soccer_match"][: self.max_events]
                detailed: dict[int, dict] = {}
                books: dict[int, dict[int, dict]] = {}
                factories = []
                for question in candidates:
                    qid = question["id"]
                    async def fetch_question(question=question, qid=qid):
                        detail = await self._get_json(client, f"{API_URL}/questions/{qid}/", {"currency_mode": "real_money"}, f"question:{qid}:real-money")
                        orderbooks = {}
                        for outcome in detail.get("outcomes", []):
                            oid = outcome["id"]
                            orderbooks[oid] = await self._get_json(
                                client, f"{API_URL}/questions/{qid}/order_book/",
                                {"currency_mode": "real_money", "outcome": oid, "position": "long"},
                                f"order-book:{qid}:{oid}:real-money",
                            )
                        return detail, orderbooks
                    factories.append(fetch_question)
                async for detail, orderbooks in as_completed_bounded(factories, 2):
                    detailed[detail["id"]] = detail
                    books[detail["id"]] = orderbooks
            received_at = datetime.now(UTC)
            seen_boards: set[Board] = set()
            for question in candidates:
                qid = question["id"]
                detail = detailed.get(qid)
                if detail is None:
                    continue
                board = Board(self.name, self.bookmaker, str(qid))
                seen_boards.add(board)
                quotes = parse_futuur_question(detail, books.get(qid, {}), received_at)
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

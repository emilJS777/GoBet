from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from ..config import Settings
from ..models import Board, Quote, QuoteBatch

BASE_URL = "https://sport.genybet.fr"
PAGE_URL = f"{BASE_URL}/football/angleterre/premier-league?channel=WEB"
ROBOTS_URL = f"{BASE_URL}/robots.txt"
LEAGUE = "Premier League"
_COMPLEX = object()
_STRING = '"(?:\\\\.|[^"\\\\])*"'
_EVENT_RE = re.compile(rf'\{{id:(?P<id>\d+),label:(?P<label>{_STRING}),url:(?P<url>{_STRING})')


def _split_top_level(text: str) -> list[str]:
    result = []
    start = 0
    stack: list[str] = []
    quote: str | None = None
    escaped = False
    pairs = {"}": "{", "]": "[", ")": "("}
    for index, char in enumerate(text):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
        elif char in "{[(":
            stack.append(char)
        elif char in "}])":
            if not stack or stack.pop() != pairs[char]:
                raise RuntimeError("Genybet Nuxt state has unbalanced delimiters")
        elif char == "," and not stack:
            result.append(text[start:index])
            start = index + 1
    if quote is not None or stack:
        raise RuntimeError("Genybet Nuxt state is truncated")
    result.append(text[start:])
    return result


def _matching_block(text: str, start: int) -> str:
    opener = text[start]
    closer = {"{": "}", "[": "]"}.get(opener)
    if closer is None:
        raise RuntimeError("Genybet Nuxt block is invalid")
    depth = 0
    quoted = False
    escaped = False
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
        elif char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    raise RuntimeError("Genybet Nuxt block is truncated")


def _primitive(value: str):
    value = value.strip()
    if value.startswith('"') and value.endswith('"'):
        try:
            return json.loads(value)
        except ValueError:
            return _COMPLEX
    if value == "true":
        return True
    if value == "false":
        return False
    if value in {"null", "void 0"}:
        return None
    if re.fullmatch(r"-?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?", value, re.I):
        try:
            return float(value) if any(char in value for char in ".eE") else int(value)
        except ValueError:
            return _COMPLEX
    return _COMPLEX


def nuxt_primitives(script: str) -> dict[str, object]:
    """Resolve only primitive IIFE arguments; never execute provider JavaScript."""
    function_start = script.find("(function(")
    args_start = script.rfind("}}(")
    if function_start < 0 or args_start < 0:
        raise RuntimeError("Genybet Nuxt IIFE is missing")
    params_end = script.find("){", function_start + 10)
    if params_end < 0:
        raise RuntimeError("Genybet Nuxt parameters are invalid")
    parameters = [item.strip() for item in script[function_start + 10:params_end].split(",")]
    tail = script[args_start + 3:].rstrip()
    if tail.endswith("));"):
        tail = tail[:-3]
    elif tail.endswith(");"):
        tail = tail[:-2]
    else:
        raise RuntimeError("Genybet Nuxt arguments are truncated")
    arguments = _split_top_level(tail)
    if len(parameters) != len(arguments):
        raise RuntimeError("Genybet Nuxt argument count mismatch")
    return {name: _primitive(value) for name, value in zip(parameters, arguments)}


def _json_string(value: str) -> str:
    try:
        result = json.loads(value)
    except ValueError:
        raise RuntimeError("Genybet string literal is invalid") from None
    if not isinstance(result, str):
        raise RuntimeError("Genybet string literal is invalid")
    return result


def _alias_value(text: str, field: str, primitives: dict[str, object]):
    match = re.search(rf'\b{re.escape(field)}:({_STRING}|[A-Za-z_$][\w$]*)', text)
    if match is None:
        return _COMPLEX
    value = match.group(1)
    return _json_string(value) if value.startswith('"') else primitives.get(value, _COMPLEX)


def _literal_field(text: str, field: str) -> str:
    match = re.search(rf'\b{re.escape(field)}:({_STRING})', text)
    if match is None:
        raise RuntimeError(f"Genybet field {field} is missing")
    return _json_string(match.group(1))


def _price(value: str) -> Decimal | None:
    try:
        price = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if Decimal(1) < price <= Decimal(1000) else None


def parse_genybet_page(html: str, received_at: datetime) -> list[Quote]:
    soup = BeautifulSoup(html, "html.parser")
    scripts = [node.string for node in soup.find_all("script") if node.string and "window.__NUXT__" in node.string]
    if len(scripts) != 1:
        raise RuntimeError("Genybet Nuxt state is missing")
    script = scripts[0]
    primitives = nuxt_primitives(script)
    quotes: list[Quote] = []
    for match in _EVENT_RE.finditer(script):
        try:
            event_text = _matching_block(script, match.start())
            event_id = match.group("id")
            label = _json_string(match.group("label"))
            path = _json_string(match.group("url"))
            starts_at = datetime.fromisoformat(_literal_field(event_text, "start"))
            if starts_at.tzinfo is None or starts_at <= received_at or not path.startswith(f"/evenement/{event_id}-"):
                continue
            teams = [item.strip() for item in label.split("/")]
            if len(teams) != 2 or not all(teams):
                continue
            home, away = teams
            choices_start = event_text.find("choices:{")
            if choices_start < 0:
                continue
            question_match = re.search(rf'question:\{{label:({_STRING})', event_text[choices_start:])
            if question_match is None or _json_string(question_match.group(1)) != "Qui va gagner le match ?":
                continue
            array_start = event_text.find("choices:[", choices_start)
            if array_start < 0:
                continue
            array_start += len("choices:")
            array_text = _matching_block(event_text, array_start)
            choice_blocks = _split_top_level(array_text[1:-1])
            if len(choice_blocks) != 3:
                continue
            prices: dict[str, Decimal] = {}
            for choice in choice_blocks:
                if _alias_value(choice, "status", primitives) != "" or _alias_value(choice, "isEmptyChoice", primitives) is not False:
                    prices = {}
                    break
                actor_match = re.search(rf'\bactor:\{{[^{{}}]*?\blabel:({_STRING})', choice)
                if actor_match is None:
                    prices = {}
                    break
                actor = _json_string(actor_match.group(1))
                code = "draw" if actor == "Nul" else "home" if actor == home else "away" if actor == away else None
                price = _price(_literal_field(choice, "oddsDisplay"))
                if code is None or code in prices or price is None:
                    prices = {}
                    break
                prices[code] = price
            if set(prices) != {"home", "draw", "away"}:
                continue
            event_url = f"{BASE_URL}{path}"
            quotes.extend(Quote(
                source="genybet", bookmaker="Genybet", source_event_id=event_id,
                sport="soccer", league=LEAGUE, home_team=home, away_team=away,
                starts_at=starts_at, market="moneyline_3way", outcome=outcome, odds=odds,
                period="full_time", collected_at=received_at, url=event_url,
            ) for outcome, odds in prices.items())
        except (RuntimeError, ValueError, TypeError):
            continue
    return quotes


class GenybetSource:
    name = "genybet"
    bookmaker = "Genybet"
    host = "sport.genybet.fr"
    is_demo = False
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.max_events = settings.genybet_max_events
        self.poll_interval = max(1, settings.genybet_poll_interval_seconds)
        self.stream_autostart = settings.genybet_stream_enabled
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
            raise RuntimeError(f"Genybet robots.txt unavailable: HTTP {response.status_code}")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch("GoBetCollector", PAGE_URL):
            raise RuntimeError("Genybet robots.txt disallows SSR collection")
        self._robots_checked = True

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(
                timeout=50, follow_redirects=True, transport=self.transport,
                headers={"User-Agent": "GoBetCollector/1.0", "Accept": "text/html"},
            ) as client:
                await self._check_robots(client)
                try:
                    response = await client.get(PAGE_URL)
                    response.raise_for_status()
                except httpx.HTTPStatusError as error:
                    raise RuntimeError(f"Genybet returned HTTP {error.response.status_code}") from None
                except httpx.RequestError as error:
                    raise RuntimeError(f"Genybet network error: {type(error).__name__}") from None
                if len(response.content) > 3_000_000:
                    raise RuntimeError("Genybet HTML exceeds 3 MB")
                html = response.text
                quotes = parse_genybet_page(html, datetime.now(UTC))
                if self.raw_repository is not None:
                    self.raw_repository.save_raw_snapshot(self.name, "premier-league:nuxt-ssr", {"content_type": "text/html", "html": html})
            by_event: dict[str, list[Quote]] = {}
            for quote in quotes:
                by_event.setdefault(quote.source_event_id, []).append(quote)
            seen_boards: set[Board] = set()
            for event_id, event_quotes in list(by_event.items())[: self.max_events]:
                board = Board(self.name, self.bookmaker, event_id)
                seen_boards.add(board)
                yield QuoteBatch(tuple(event_quotes), replace_boards=True)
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

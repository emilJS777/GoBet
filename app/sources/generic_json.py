from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch
from ..normalization import normalize_outcome


def _resolve(data, path: str | None):
    if not path:
        return data
    current = data
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def _items(value) -> list[dict]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        result = []
        for key, item in value.items():
            if isinstance(item, dict):
                result.append({**item, "_key": item.get("_key", key)})
        return result
    return []


def _name(value, default: str = "") -> str:
    if isinstance(value, dict):
        return str(value.get("name") or value.get("key") or value.get("slug") or default)
    return str(value if value is not None else default)


def _time(value, fallback: datetime) -> datetime:
    if value is None:
        return fallback
    if isinstance(value, (int, float)) or str(value).isdigit():
        numeric = float(value)
        return datetime.fromtimestamp(numeric / 1000 if numeric > 10_000_000_000 else numeric, UTC)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _secret(value):
    if isinstance(value, dict):
        return {key: _secret(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_secret(item) for item in value]
    if isinstance(value, str):
        match = re.fullmatch(r"\$\{([A-Z_][A-Z0-9_]*)\}", value)
        if match:
            resolved = os.getenv(match.group(1))
            if not resolved:
                raise ValueError(f"Required collector secret {match.group(1)} is not configured")
            return resolved
    return value


@dataclass(frozen=True)
class GenericCollectorConfig:
    name: str
    bookmaker: str
    url: str
    mapping: dict
    headers: dict
    params: dict
    permission_confirmed: bool
    respect_robots: bool
    poll_interval_seconds: int
    stream_enabled: bool
    max_events: int

    @classmethod
    def from_dict(cls, data: dict) -> "GenericCollectorConfig":
        name = str(data.get("name", ""))
        bookmaker = str(data.get("bookmaker", ""))
        url = str(data.get("url", ""))
        parsed = urlsplit(url)
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", name):
            raise ValueError("Generic collector name must be a safe unique slug")
        if not bookmaker or parsed.scheme != "https" or not parsed.hostname or parsed.username:
            raise ValueError(f"Generic collector {name} requires a public HTTPS URL without userinfo")
        if data.get("permission_confirmed") is not True:
            raise ValueError(f"Generic collector {name} requires permission_confirmed=true")
        mapping = data.get("mapping") or {}
        required = {"events", "event_id", "home", "away", "start", "markets", "market_name", "outcomes", "outcome_name", "odds", "market_map"}
        if not required <= set(mapping):
            raise ValueError(f"Generic collector {name} has incomplete mapping: {sorted(required - set(mapping))}")
        return cls(
            name=name,
            bookmaker=bookmaker,
            url=url,
            mapping=mapping,
            headers=_secret(data.get("headers") or {}),
            params=_secret(data.get("params") or {}),
            permission_confirmed=True,
            respect_robots=bool(data.get("respect_robots", True)),
            poll_interval_seconds=max(1, int(data.get("poll_interval_seconds", 15))),
            stream_enabled=bool(data.get("stream_enabled", True)),
            max_events=max(1, int(data.get("max_events", 100))),
        )


class GenericJsonSource:
    is_demo = False
    snapshot_mode = "complete"

    def __init__(self, config: GenericCollectorConfig, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.config = config
        self.name = config.name
        self.bookmaker = config.bookmaker
        self.host = urlsplit(config.url).hostname or self.name
        self.transport = transport
        self.raw_repository = raw_repository
        self.stream_autostart = config.stream_enabled
        self._poll_lock = asyncio.Lock()
        self._robots_checked = False

    def _safe_endpoint(self) -> str:
        parsed = urlsplit(self.config.url)
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"

    async def _check_robots(self, client: httpx.AsyncClient) -> None:
        if self._robots_checked or not self.config.respect_robots:
            return
        parsed = urlsplit(self.config.url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        response = await client.get(robots_url)
        if response.status_code == 404:
            self._robots_checked = True
            return
        if response.status_code != 200:
            raise RuntimeError(f"robots.txt unavailable for {self.host}: HTTP {response.status_code}")
        text = response.text
        if "user-agent" not in text.casefold():
            raise RuntimeError(f"robots.txt for {self.host} is invalid")
        parser = RobotFileParser()
        parser.parse(text.splitlines())
        if not parser.can_fetch("GoBetCollector", self.config.url):
            raise RuntimeError(f"robots.txt disallows collector endpoint for {self.host}")
        self._robots_checked = True

    async def _get(self, client: httpx.AsyncClient):
        await self._check_robots(client)
        try:
            response = await client.get(self.config.url, headers=self.config.headers, params=self.config.params)
            response.raise_for_status()
            if int(response.headers.get("content-length", "0") or 0) > 5_000_000:
                raise RuntimeError(f"Collector {self.name} payload exceeds 5 MB")
            raw = await response.aread()
            if len(raw) > 5_000_000:
                raise RuntimeError(f"Collector {self.name} payload exceeds 5 MB")
            payload = json.loads(raw)
            if self.raw_repository is not None:
                self.raw_repository.save_raw_snapshot(self.name, self._safe_endpoint(), payload)
            return payload
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Collector {self.name} returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Collector {self.name} network error: {type(error).__name__}") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RuntimeError(f"Collector {self.name} returned invalid JSON") from None

    def parse(self, payload, received_at: datetime) -> list[Quote]:
        mapping = self.config.mapping
        quotes: list[Quote] = []
        market_map = {str(key).casefold(): value for key, value in mapping["market_map"].items()}
        outcome_map = {str(key).casefold(): value for key, value in (mapping.get("outcome_map") or {}).items()}
        for event in _items(_resolve(payload, mapping["events"]))[: self.config.max_events]:
            try:
                event_id = str(_resolve(event, mapping["event_id"]))
                home = _name(_resolve(event, mapping["home"]))
                away = _name(_resolve(event, mapping["away"]))
                if not event_id or event_id == "None" or not home or not away:
                    continue
                sport = _name(_resolve(event, mapping.get("sport")), mapping.get("sport_default", "unknown"))
                league = _name(_resolve(event, mapping.get("league")), mapping.get("league_default", self.bookmaker))
                starts_at = _time(_resolve(event, mapping["start"]), received_at)
                for market in _items(_resolve(event, mapping["markets"])):
                    raw_market = _name(_resolve(market, mapping["market_name"]) or market.get("_key"))
                    canonical = market_map.get(raw_market.casefold())
                    if not canonical:
                        continue
                    for selection in _items(_resolve(market, mapping["outcomes"])):
                        raw_outcome = _name(_resolve(selection, mapping["outcome_name"]) or selection.get("_key"))
                        outcome = outcome_map.get(raw_outcome.casefold(), normalize_outcome(raw_outcome))
                        enabled_path = mapping.get("enabled")
                        if enabled_path and _resolve(selection, enabled_path) is False:
                            continue
                        line_value = _resolve(selection, mapping.get("line"))
                        if line_value is None:
                            line_value = _resolve(market, mapping.get("line"))
                        try:
                            line = Decimal(str(line_value)) if line_value is not None else None
                            odds = Decimal(str(_resolve(selection, mapping["odds"])))
                            if odds <= 1:
                                continue
                            updated_path = mapping.get("updated_at")
                            collected = _time(_resolve(selection, updated_path) if updated_path else None, received_at)
                            quotes.append(Quote(
                                source=self.name,
                                bookmaker=self.bookmaker,
                                source_event_id=event_id,
                                sport=sport,
                                league=league,
                                home_team=home,
                                away_team=away,
                                starts_at=starts_at,
                                market=canonical,
                                outcome=outcome,
                                odds=odds,
                                line=line,
                                period=str(mapping.get("period", "full_time")),
                                collected_at=collected,
                                url=mapping.get("event_url"),
                            ))
                        except (InvalidOperation, ValueError):
                            continue
            except (TypeError, ValueError):
                continue
        return quotes

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(timeout=25, follow_redirects=False, transport=self.transport) as client:
                payload = await self._get(client)
                received_at = datetime.now(UTC)
                quotes = self.parse(payload, received_at)
                boards: dict[Board, list[Quote]] = {}
                for quote in quotes:
                    boards.setdefault(Board(self.name, self.bookmaker, quote.source_event_id), []).append(quote)
                for board, board_quotes in boards.items():
                    yield QuoteBatch(tuple(board_quotes), replace_boards=True)

    async def fetch(self) -> list[Quote]:
        return [quote async for batch in self.fetch_batches() for quote in batch.quotes]

    async def stream_batches(self):
        while True:
            async for batch in self.fetch_batches():
                yield batch
            await asyncio.sleep(self.config.poll_interval_seconds)


def load_generic_sources(settings: Settings, raw_repository=None) -> list[GenericJsonSource]:
    payload = json.loads(settings.direct_collectors_json or "[]")
    if not isinstance(payload, list):
        raise ValueError("DIRECT_COLLECTORS_JSON must be a JSON array")
    sources = [GenericJsonSource(GenericCollectorConfig.from_dict(item), raw_repository=raw_repository) for item in payload]
    names = [source.name for source in sources]
    if len(names) != len(set(names)):
        raise ValueError("Generic collector names must be unique")
    return sources

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx

from ..config import Settings
from ..models import Board, Quote, QuoteBatch
from .cloudbet import CloudbetSource
from .concurrency import as_completed_bounded

PUBLIC_BASE = "https://www.cloudbet.com"
PUBLIC_HEADERS = {
    "User-Agent": "GoBetCollector/1.0",
    "Accept": "application/json",
    "Referer": "https://www.cloudbet.com/en/sports",
}


class CloudbetPublicSource(CloudbetSource):
    name = "cloudbet-public"
    host = "www.cloudbet.com"
    snapshot_mode = "delta"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None, raw_repository=None):
        self.competitions = settings.cloudbet_public_competitions
        self.max_events = settings.cloudbet_public_max_events
        self.poll_interval = max(1, settings.cloudbet_public_poll_interval_seconds)
        self.parallelism = max(1, settings.collection_source_parallelism)
        self.stream_autostart = settings.cloudbet_public_stream_enabled
        self.transport = transport
        self.raw_repository = raw_repository
        self._sequences: dict[str, str] = {}
        self._active_boards: set[Board] = set()
        self._poll_lock = asyncio.Lock()

    async def _get_public(self, client: httpx.AsyncClient, url: str) -> dict:
        try:
            response = await client.get(url, headers=PUBLIC_HEADERS)
            response.raise_for_status()
            if len(response.content) > 5_000_000:
                raise RuntimeError("Cloudbet public payload exceeds 5 MB")
            payload = response.json()
            if self.raw_repository is not None:
                from urllib.parse import urlsplit
                parsed = urlsplit(url)
                self.raw_repository.save_raw_snapshot(self.name, f"{parsed.scheme}://{parsed.netloc}{parsed.path}", payload)
            return payload
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Cloudbet public returned HTTP {error.response.status_code}") from None
        except httpx.RequestError as error:
            raise RuntimeError(f"Cloudbet public network error: {type(error).__name__}") from None
        except ValueError:
            raise RuntimeError("Cloudbet public returned invalid JSON") from None

    async def fetch_batches(self):
        async with self._poll_lock:
            async with httpx.AsyncClient(timeout=30, follow_redirects=True, transport=self.transport) as client:
                factories = []
                seen_boards: set[Board] = set()
                for competition_key in self.competitions:
                    payload = await self._get_public(
                        client,
                        f"{PUBLIC_BASE}/sports-api/v7/competitions/{competition_key}?include=events&include=events.bets&locale=en",
                    )
                    events = payload.get("data", {}).get("events", [])[: self.max_events]
                    for event in events:
                        event_id = str(event.get("id"))
                        if not event_id or event_id == "None":
                            continue
                        board = Board(self.name, self.bookmaker, event_id)
                        seen_boards.add(board)

                        def event_task(event_id=event_id):
                            async def fetch_event():
                                return event_id, await self._get_public(
                                    client,
                                    f"{PUBLIC_BASE}/sports-api/c/v6/sports/events/{event_id}?entities=all&locale=en",
                                )
                            return fetch_event

                        factories.append(event_task())
                async for event_id, event in as_completed_bounded(factories, self.parallelism):
                    sequence = str(event.get("sequence", ""))
                    if sequence and self._sequences.get(event_id) == sequence:
                        continue
                    competition = event.get("competition") or {}
                    received_at = datetime.now(UTC)
                    quotes = self.parse_event(event, competition, received_at)
                    board = Board(self.name, self.bookmaker, event_id)
                    yield QuoteBatch(tuple(quotes), replace_boards=True, clear_boards=() if quotes else (board,))
                    if sequence:
                        self._sequences[event_id] = sequence
                for board in self._active_boards - seen_boards:
                    yield QuoteBatch((), replace_boards=True, clear_boards=(board,))
                self._active_boards = seen_boards

    async def stream_batches(self):
        while True:
            async for batch in self.fetch_batches():
                yield batch
            await asyncio.sleep(self.poll_interval)

from __future__ import annotations

import asyncio
import hashlib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta

from .arbitrage import market_key
from .models import Board, EventGroup, Quote, board_of, quote_key
from .normalization import normalize_sport, normalize_team, similar_participants

QuoteKey = tuple[str, ...]
MarketKey = tuple[str, str, str]
AffectedKey = tuple[str, MarketKey]


def event_key_for(quote: Quote) -> str:
    identity = "|".join((
        normalize_sport(quote.sport), normalize_team(quote.home_team),
        normalize_team(quote.away_team), quote.starts_at.isoformat(),
    ))
    return hashlib.sha256(identity.encode()).hexdigest()[:20]


@dataclass
class EventState:
    key: str
    reference: Quote
    quotes: dict[QuoteKey, Quote] = field(default_factory=dict)

    def event(self) -> EventGroup:
        representative = max(self.quotes.values(), key=lambda item: item.collected_at)
        return EventGroup(
            key=self.key,
            sport=representative.sport,
            league=representative.league,
            home_team=representative.home_team,
            away_team=representative.away_team,
            starts_at=min(item.starts_at for item in self.quotes.values()),
            quotes=tuple(self.quotes.values()),
        )


class RealtimeQuoteIndex:
    """In-memory quote/board/event index; only affected markets need recalculation."""

    def __init__(self, quotes: list[Quote] | None = None):
        self.states: dict[str, EventState] = {}
        self._quote_count = 0
        self.quote_states: dict[QuoteKey, str] = {}
        self.board_quotes: dict[Board, set[QuoteKey]] = defaultdict(set)
        self.participant_states: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        self.sport_states: dict[str, set[str]] = defaultdict(set)
        for quote in quotes or []:
            self.upsert([quote])

    @staticmethod
    def _participants(quote: Quote) -> tuple[str, str, str]:
        return (
            normalize_sport(quote.sport), normalize_team(quote.home_team),
            normalize_team(quote.away_team),
        )

    def _find_state(self, quote: Quote) -> EventState | None:
        candidate_keys = set(self.participant_states.get(self._participants(quote), set()))
        if not candidate_keys:
            # Fuzzy fallback is limited to one sport; exact normalized names are O(1).
            candidate_keys = set(self.sport_states.get(normalize_sport(quote.sport), set()))
        candidates: list[tuple[float, EventState]] = []
        for key in candidate_keys:
            state = self.states.get(key)
            if not state:
                continue
            difference = abs(quote.starts_at - state.reference.starts_at)
            if difference <= timedelta(minutes=10) and similar_participants(state.reference, quote):
                candidates.append((difference.total_seconds(), state))
        return min(candidates, key=lambda item: item[0])[1] if candidates else None

    def _add_state(self, quote: Quote) -> EventState:
        state = EventState(event_key_for(quote), quote)
        # A hash collision or identical identity simply reuses the existing state.
        state = self.states.get(state.key, state)
        self.states[state.key] = state
        self.participant_states[self._participants(state.reference)].add(state.key)
        self.sport_states[normalize_sport(state.reference.sport)].add(state.key)
        return state

    def _remove_state(self, key: str) -> None:
        state = self.states.pop(key, None)
        if not state:
            return
        participants = self._participants(state.reference)
        self.participant_states[participants].discard(key)
        if not self.participant_states[participants]:
            self.participant_states.pop(participants, None)
        sport = normalize_sport(state.reference.sport)
        self.sport_states[sport].discard(key)
        if not self.sport_states[sport]:
            self.sport_states.pop(sport, None)

    def remove_keys(self, keys: set[QuoteKey]) -> set[AffectedKey]:
        affected: set[AffectedKey] = set()
        for key in keys:
            event_key = self.quote_states.get(key)
            if event_key is None:
                continue
            state = self.states[event_key]
            quote = state.quotes.pop(key)
            self._quote_count -= 1
            affected.add((event_key, market_key(quote.market, quote.period, quote.line)))
            board = board_of(quote)
            self.board_quotes[board].discard(key)
            if not self.board_quotes[board]:
                self.board_quotes.pop(board, None)
            self.quote_states.pop(key, None)
            if not state.quotes:
                self._remove_state(event_key)
        return affected

    def upsert(self, quotes: list[Quote]) -> set[AffectedKey]:
        affected: set[AffectedKey] = set()
        for quote in quotes:
            key = quote_key(quote)
            existing_event_key = self.quote_states.get(key)
            if existing_event_key is not None:
                existing = self.states[existing_event_key].quotes[key]
                if quote.collected_at < existing.collected_at:
                    continue
            affected |= self.remove_keys({key})
            state = self._find_state(quote) or self._add_state(quote)
            state.quotes[key] = quote
            self._quote_count += 1
            self.quote_states[key] = state.key
            self.board_quotes[board_of(quote)].add(key)
            affected.add((state.key, market_key(quote.market, quote.period, quote.line)))
        return affected

    def replace_board(self, board: Board, quotes: list[Quote]) -> set[AffectedKey]:
        affected = self.remove_keys(set(self.board_quotes.get(board, set())))
        affected |= self.upsert(quotes)
        return affected

    def event(self, key: str) -> EventGroup | None:
        state = self.states.get(key)
        return state.event() if state and state.quotes else None

    def all_events(self) -> list[EventGroup]:
        return [state.event() for state in self.states.values() if state.quotes]

    def all_quotes(self) -> list[Quote]:
        return [quote for state in self.states.values() for quote in state.quotes.values()]

    @property
    def quote_count(self) -> int:
        return self._quote_count

    def market_keys(self, event_key: str) -> set[MarketKey]:
        state = self.states.get(event_key)
        if not state:
            return set()
        return {market_key(quote.market, quote.period, quote.line) for quote in state.quotes.values()}

    def quotes_for_market(self, event_key: str, key: MarketKey) -> list[Quote]:
        state = self.states.get(event_key)
        if not state:
            return []
        return [
            quote for quote in state.quotes.values()
            if market_key(quote.market, quote.period, quote.line) == key
        ]


class UpdateBroker:
    def __init__(self):
        self._subscribers: set[asyncio.Queue] = set()
        self.version = 0

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def publish(self, message: dict) -> dict:
        self.version += 1
        message = {**message, "version": self.version}
        for queue in tuple(self._subscribers):
            if queue.full():
                try:
                    while True:
                        queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                queue.put_nowait({"type": "resync_required", "version": self.version})
            queue.put_nowait(message)
        return message

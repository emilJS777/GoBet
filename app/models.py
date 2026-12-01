from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class Quote:
    source: str
    bookmaker: str
    source_event_id: str
    sport: str
    league: str
    home_team: str
    away_team: str
    starts_at: datetime
    market: str
    outcome: str
    odds: Decimal
    collected_at: datetime
    line: Decimal | None = None
    period: str = "full_time"
    url: str | None = None

    def __post_init__(self) -> None:
        if self.odds <= Decimal("1"):
            raise ValueError("Decimal odds must be greater than 1")
        if self.starts_at.tzinfo is None or self.collected_at.tzinfo is None:
            raise ValueError("Quote timestamps must be timezone-aware")
        if not self.source_event_id.strip():
            raise ValueError("source_event_id is required")


@dataclass(frozen=True, slots=True)
class Board:
    source: str
    bookmaker: str
    source_event_id: str


@dataclass(frozen=True, slots=True)
class QuoteBatch:
    quotes: tuple[Quote, ...]
    replace_boards: bool = True
    clear_boards: tuple[Board, ...] = ()


def board_of(quote: Quote) -> Board:
    return Board(quote.source, quote.bookmaker, quote.source_event_id)


def quote_key(quote: Quote) -> tuple[str, ...]:
    return (
        quote.source, quote.bookmaker, quote.source_event_id, quote.market,
        quote.outcome, quote.period, "" if quote.line is None else format(quote.line.normalize(), "f"),
    )


@dataclass(frozen=True, slots=True)
class EventGroup:
    key: str
    sport: str
    league: str
    home_team: str
    away_team: str
    starts_at: datetime
    quotes: tuple[Quote, ...]


@dataclass(frozen=True, slots=True)
class Stake:
    quote: Quote
    amount: Decimal
    payout: Decimal


@dataclass(frozen=True, slots=True)
class ScenarioReturn:
    name: str
    return_amount: Decimal
    profit: Decimal


@dataclass(frozen=True, slots=True)
class Opportunity:
    id: str
    event_key: str
    sport: str
    league: str
    home_team: str
    away_team: str
    starts_at: datetime
    market: str
    period: str
    line: Decimal | None
    stakes: tuple[Stake, ...]
    inverse_sum: Decimal
    roi_percent: Decimal
    bank: Decimal
    theoretical_profit: Decimal
    minimum_return: Decimal
    profit_after_rounding: Decimal
    guaranteed_after_rounding: bool
    is_stale: bool
    found_at: datetime
    maximum_return: Decimal = Decimal(0)
    max_theoretical_profit: Decimal = Decimal(0)
    risk_free_after_rounding: bool = True
    settlement: str = "exclusive"
    scenario_returns: tuple[ScenarioReturn, ...] = ()

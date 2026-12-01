from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_FLOOR
from typing import Iterable

from .markets import (
    REQUIRED_OUTCOMES,
    Scenario,
    build_scenarios,
    needs_scenario,
    optimize_stakes,
    outcomes_for_market,
)
from .models import EventGroup, Opportunity, Quote, ScenarioReturn, Stake
from .normalization import group_events, normalize_outcome

CENT = Decimal("0.01")
D = Decimal


def line_key(line: Decimal | None) -> str:
    return "" if line is None else format(line.normalize(), "f")


def market_key(market: str, period: str, line: Decimal | None) -> tuple[str, str, str]:
    return (market, period, line_key(line))


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_DOWN)


def round_amounts(bank: Decimal, raw: Iterable[Decimal]) -> tuple[Decimal, ...]:
    """Largest-remainder rounding keeps the allocated total exactly equal to bank."""
    raw = list(raw)
    floors = [(value / CENT).to_integral_value(rounding=ROUND_FLOOR) for value in raw]
    cents_left = int((bank / CENT).to_integral_value(rounding=ROUND_FLOOR) - sum(floors))
    remainder_order = sorted(
        range(len(raw)),
        key=lambda index: raw[index] - floors[index] * CENT,
        reverse=True,
    )
    for index in remainder_order[:cents_left]:
        floors[index] += 1
    return tuple(floors[index] * CENT for index in range(len(raw)))


def allocate_stakes(bank: Decimal, quotes: list[Quote], inverse_sum: Decimal) -> tuple[Decimal, ...]:
    if bank <= 0:
        raise ValueError("Bank must be positive")
    return round_amounts(bank, [bank / quote.odds / inverse_sum for quote in quotes])


class ArbitrageEngine:
    def find(
        self,
        quotes: Iterable[Quote],
        *,
        bank: Decimal = D("1000"),
        min_roi: Decimal = D("0"),
        max_age_seconds: int = 300,
        include_stale: bool = False,
        now: datetime | None = None,
    ) -> list[Opportunity]:
        now = now or datetime.now(UTC)
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        max_age = timedelta(seconds=max_age_seconds)
        eligible: list[Quote] = []
        for quote in quotes:
            age = now - quote.collected_at
            if age > max_age and not include_stale:
                continue
            if outcomes_for_market(quote.market):
                eligible.append(quote)

        opportunities: list[Opportunity] = []
        for event in group_events(eligible):
            opportunities.extend(self.scan_event(event, bank=bank, min_roi=min_roi, max_age=max_age, now=now))
        return sorted(opportunities, key=lambda item: (item.roi_percent, item.found_at), reverse=True)

    def scan_event(
        self,
        event: EventGroup,
        *,
        bank: Decimal,
        min_roi: Decimal,
        max_age: timedelta,
        now: datetime,
    ) -> list[Opportunity]:
        markets: dict[tuple[str, str, str], list[Quote]] = defaultdict(list)
        for quote in event.quotes:
            markets[market_key(quote.market, quote.period, quote.line)].append(quote)
        found: list[Opportunity] = []
        for (market, period, _), market_quotes in markets.items():
            opportunity = self.scan_market(
                event, market, period, market_quotes,
                bank=bank, min_roi=min_roi, max_age=max_age, now=now,
            )
            if opportunity:
                found.append(opportunity)
        return found

    def scan_market(
        self,
        event: EventGroup,
        market: str,
        period: str,
        market_quotes: list[Quote],
        *,
        bank: Decimal,
        min_roi: Decimal,
        max_age: timedelta,
        now: datetime,
    ) -> Opportunity | None:
        required = outcomes_for_market(market)
        if not required or not market_quotes:
            return None
        by_outcome: dict[str, list[Quote]] = defaultdict(list)
        for quote in market_quotes:
            outcome = normalize_outcome(quote.outcome)
            if outcome in required:
                by_outcome[outcome].append(quote)
        if any(outcome not in by_outcome for outcome in required):
            return None

        best = [max(by_outcome[outcome], key=lambda item: item.odds) for outcome in required]
        if len({quote.bookmaker for quote in best}) < 2:
            return None
        if needs_scenario(market, best[0].line):
            return self._scenario_opportunity(event, market, period, best, bank, min_roi, max_age, now)
        return self._exclusive_opportunity(event, market, period, best, bank, min_roi, max_age, now)

    def _exclusive_opportunity(
        self,
        event: EventGroup,
        market: str,
        period: str,
        best: list[Quote],
        bank: Decimal,
        min_roi: Decimal,
        max_age: timedelta,
        now: datetime,
    ) -> Opportunity | None:
        inverse_sum = sum((D(1) / quote.odds for quote in best), D(0))
        if inverse_sum >= 1:
            return None
        roi = (D(1) / inverse_sum - D(1)) * D(100)
        if roi < min_roi:
            return None
        amounts = allocate_stakes(bank, best, inverse_sum)
        stakes = tuple(
            Stake(quote=quote, amount=amount, payout=_money(amount * quote.odds))
            for quote, amount in zip(best, amounts, strict=True)
        )
        scenario_returns = tuple(
            ScenarioReturn(quote.outcome, stake.payout, stake.payout - bank)
            for quote, stake in zip(best, stakes, strict=True)
        )
        minimum_return = min(item.return_amount for item in scenario_returns)
        maximum_return = max(item.return_amount for item in scenario_returns)
        theoretical_return = bank / inverse_sum
        profit_after_rounding = minimum_return - bank
        return self._make_opportunity(
            event, market, period, best, stakes, inverse_sum, roi, bank,
            theoretical_return - bank, theoretical_return - bank,
            minimum_return, maximum_return, profit_after_rounding,
            profit_after_rounding > 0, profit_after_rounding >= 0,
            any(now - quote.collected_at > max_age for quote in best), now,
            "exclusive", scenario_returns,
        )

    def _scenario_opportunity(
        self,
        event: EventGroup,
        market: str,
        period: str,
        best: list[Quote],
        bank: Decimal,
        min_roi: Decimal,
        max_age: timedelta,
        now: datetime,
    ) -> Opportunity | None:
        scenarios = build_scenarios(market, best[0].line, best)
        optimized = optimize_stakes(bank, best, scenarios)
        if optimized is None:
            return None
        raw_amounts, raw_returns = optimized
        raw_minimum = min(raw_returns)
        raw_maximum = max(raw_returns)
        # Include risk-free refund portfolios, but never a position that can lose.
        if raw_minimum < bank or raw_maximum <= bank:
            return None
        roi = (raw_minimum / bank - D(1)) * D(100)
        if roi < min_roi:
            return None

        amounts = round_amounts(bank, raw_amounts)
        rounded_returns = self._rounded_returns(amounts, best, scenarios)
        scenario_returns = tuple(
            ScenarioReturn(scenario.name, _money(return_amount), _money(return_amount) - bank)
            for scenario, return_amount in zip(scenarios, rounded_returns, strict=True)
        )
        minimum_return = min(item.return_amount for item in scenario_returns)
        maximum_return = max(item.return_amount for item in scenario_returns)
        stakes = tuple(
            Stake(
                quote=quote,
                amount=amount,
                payout=max(_money(amount * scenario.payoffs[index].multiplier(quote.odds)) for scenario in scenarios),
            )
            for index, (quote, amount) in enumerate(zip(best, amounts, strict=True))
        )
        synthetic_inverse_sum = bank / raw_minimum
        profit_after_rounding = minimum_return - bank
        settlement = "refund" if abs(raw_minimum - bank) < D("1e-12") else "scenario"
        return self._make_opportunity(
            event, market, period, best, stakes, synthetic_inverse_sum, roi, bank,
            raw_minimum - bank, raw_maximum - bank,
            minimum_return, maximum_return, profit_after_rounding,
            profit_after_rounding > 0, profit_after_rounding >= 0,
            any(now - quote.collected_at > max_age for quote in best), now,
            settlement, scenario_returns,
        )

    @staticmethod
    def _rounded_returns(amounts: tuple[Decimal, ...], quotes: list[Quote], scenarios: list[Scenario]) -> list[Decimal]:
        return [
            sum(
                (_money(amount * scenario.payoffs[index].multiplier(quote.odds)) for index, (amount, quote) in enumerate(zip(amounts, quotes, strict=True))),
                D(0),
            )
            for scenario in scenarios
        ]

    @staticmethod
    def _make_opportunity(
        event: EventGroup,
        market: str,
        period: str,
        best: list[Quote],
        stakes: tuple[Stake, ...],
        inverse_sum: Decimal,
        roi: Decimal,
        bank: Decimal,
        theoretical_profit: Decimal,
        max_theoretical_profit: Decimal,
        minimum_return: Decimal,
        maximum_return: Decimal,
        profit_after_rounding: Decimal,
        guaranteed: bool,
        risk_free: bool,
        is_stale: bool,
        now: datetime,
        settlement: str,
        scenario_returns: tuple[ScenarioReturn, ...],
    ) -> Opportunity:
        identity = "|".join(
            [event.key, market, period, line_key(best[0].line)]
            + [f"{quote.outcome}:{quote.bookmaker}" for quote in best]
        )
        return Opportunity(
            id=hashlib.sha256(identity.encode()).hexdigest()[:20],
            event_key=event.key,
            sport=event.sport,
            league=event.league,
            home_team=event.home_team,
            away_team=event.away_team,
            starts_at=event.starts_at,
            market=market,
            period=period,
            line=best[0].line,
            stakes=stakes,
            inverse_sum=inverse_sum,
            roi_percent=roi,
            bank=bank,
            theoretical_profit=theoretical_profit,
            minimum_return=minimum_return,
            profit_after_rounding=profit_after_rounding,
            guaranteed_after_rounding=guaranteed,
            is_stale=is_stale,
            found_at=now,
            maximum_return=maximum_return,
            max_theoretical_profit=max_theoretical_profit,
            risk_free_after_rounding=risk_free,
            settlement=settlement,
            scenario_returns=scenario_returns,
        )

    def rebank(self, item: Opportunity, bank: Decimal, now: datetime | None = None) -> Opportunity:
        if bank == item.bank:
            return item
        event = EventGroup(
            key=item.event_key,
            sport=item.sport,
            league=item.league,
            home_team=item.home_team,
            away_team=item.away_team,
            starts_at=item.starts_at,
            quotes=tuple(stake.quote for stake in item.stakes),
        )
        recalculated = self.scan_market(
            event, item.market, item.period, list(event.quotes),
            bank=bank, min_roi=D(0), max_age=timedelta(days=3650),
            now=now or item.found_at,
        )
        if recalculated is None:
            raise ValueError("Opportunity is no longer valid")
        return replace(recalculated, is_stale=item.is_stale, found_at=item.found_at)

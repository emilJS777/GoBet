from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.arbitrage import ArbitrageEngine
from app.models import Quote

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
START = NOW + timedelta(hours=3)


def quote(
    bookmaker: str,
    outcome: str,
    odds: str,
    *,
    market: str = "moneyline_2way",
    line: str | None = None,
    home: str = "Team A",
    away: str = "Team B",
    collected_at: datetime = NOW,
    starts_at: datetime = START,
    source: str | None = None,
) -> Quote:
    return Quote(
        source=source or bookmaker,
        bookmaker=bookmaker,
        source_event_id=f"{home}-{away}",
        sport="soccer",
        league="Test league",
        home_team=home,
        away_team=away,
        starts_at=starts_at,
        market=market,
        outcome=outcome,
        odds=Decimal(odds),
        line=Decimal(line) if line is not None else None,
        collected_at=collected_at,
    )


def find(quotes, **kwargs):
    return ArbitrageEngine().find(quotes, now=NOW, **kwargs)


def test_two_way_arbitrage_and_exact_stakes():
    result = find([quote("A", "home", "2.10"), quote("B", "away", "2.10")])
    assert len(result) == 1
    opportunity = result[0]
    assert opportunity.inverse_sum == 2 * Decimal(1) / Decimal("2.1")
    assert opportunity.roi_percent == Decimal("5.00")
    assert [stake.amount for stake in opportunity.stakes] == [Decimal("500.00"), Decimal("500.00")]
    assert opportunity.minimum_return == Decimal("1050.00")
    assert opportunity.profit_after_rounding == Decimal("50.00")
    assert opportunity.guaranteed_after_rounding


def test_three_way_arbitrage_uses_all_required_outcomes():
    quotes = [
        quote("A", "home", "2.20", market="moneyline_3way"),
        quote("A", "draw", "3.20", market="moneyline_3way"),
        quote("B", "away", "4.10", market="moneyline_3way"),
        quote("B", "draw", "3.80", market="moneyline_3way"),
        quote("C", "away", "5.00", market="moneyline_3way"),
    ]
    result = find(quotes)
    assert len(result) == 1
    assert len(result[0].stakes) == 3
    assert sum(stake.amount for stake in result[0].stakes) == Decimal("1000")
    assert result[0].roi_percent > 0


def test_missing_draw_is_not_treated_as_two_way_market():
    quotes = [
        quote("A", "home", "2.20", market="moneyline_3way"),
        quote("B", "away", "5.00", market="moneyline_3way"),
    ]
    assert find(quotes) == []


def test_non_arbitrage_and_single_bookmaker_are_excluded():
    assert find([quote("A", "home", "1.80"), quote("B", "away", "2.00")]) == []
    assert find([quote("A", "home", "2.10"), quote("A", "away", "2.10")]) == []


def test_best_price_is_selected_per_outcome():
    result = find([
        quote("A", "home", "1.90"),
        quote("B", "home", "2.20"),
        quote("C", "away", "2.00"),
    ])
    assert len(result) == 1
    home_stake = next(stake for stake in result[0].stakes if stake.quote.outcome == "home")
    assert home_stake.quote.bookmaker == "B"


def test_stale_quotes_are_excluded_unless_requested():
    quotes = [
        quote("A", "home", "2.10", collected_at=NOW - timedelta(minutes=20)),
        quote("B", "away", "2.10", collected_at=NOW - timedelta(minutes=20)),
    ]
    assert find(quotes, max_age_seconds=300) == []
    result = find(quotes, max_age_seconds=300, include_stale=True)
    assert len(result) == 1
    assert result[0].is_stale


def test_different_total_lines_never_mix():
    quotes = [
        quote("A", "over", "2.10", market="totals", line="2.5"),
        quote("B", "under", "2.10", market="totals", line="3.5"),
    ]
    assert find(quotes) == []


def test_rounding_preserves_bank_and_reports_negative_rounded_profit():
    result = find(
        [
            quote("A", "home", "2.001", market="moneyline_3way"),
            quote("B", "draw", "4.001", market="moneyline_3way"),
            quote("C", "away", "8.001", market="moneyline_3way"),
        ],
        bank=Decimal("0.03"),
    )
    assert len(result) == 1
    assert sum(stake.amount for stake in result[0].stakes) == Decimal("0.03")
    assert not result[0].guaranteed_after_rounding
    assert result[0].profit_after_rounding < 0


def test_min_roi_filter():
    quotes = [quote("A", "home", "2.10"), quote("B", "away", "2.10")]
    assert len(find(quotes, min_roi=Decimal("5"))) == 1
    assert find(quotes, min_roi=Decimal("5.01")) == []

from decimal import Decimal

from app.arbitrage import ArbitrageEngine
from test_arbitrage import NOW, find, quote


def test_double_chance_uses_payoff_matrix_not_classic_inverse_sum():
    result = find([
        quote("A", "home_draw", "3.00", market="double_chance"),
        quote("B", "home_away", "3.00", market="double_chance"),
        quote("C", "draw_away", "3.00", market="double_chance"),
    ])
    assert len(result) == 1
    opportunity = result[0]
    assert opportunity.settlement == "scenario"
    assert opportunity.roi_percent == Decimal("100")
    assert len(opportunity.scenario_returns) == 3
    assert all(item.return_amount >= Decimal("1999.90") for item in opportunity.scenario_returns)
    assert opportunity.inverse_sum == Decimal("0.5")  # synthetic bank/min-return
    assert abs(sum(Decimal(1) / stake.quote.odds for stake in opportunity.stakes) - 1) < Decimal("1e-20")  # classic formula is not applicable


def test_draw_no_bet_is_reported_as_refund_arbitrage():
    result = find([
        quote("A", "home", "3.00", market="draw_no_bet"),
        quote("B", "away", "3.00", market="draw_no_bet"),
    ])
    assert len(result) == 1
    opportunity = result[0]
    assert opportunity.settlement == "refund"
    assert opportunity.roi_percent == 0
    assert opportunity.minimum_return == Decimal("1000.00")
    assert opportunity.maximum_return == Decimal("1500.00")
    assert opportunity.max_theoretical_profit == Decimal("500")
    assert opportunity.risk_free_after_rounding
    assert not opportunity.guaranteed_after_rounding
    assert find([
        quote("A", "home", "3.00", market="draw_no_bet"),
        quote("B", "away", "3.00", market="draw_no_bet"),
    ], min_roi=Decimal("0.01")) == []


def test_whole_total_push_is_not_overstated_as_guaranteed_profit():
    result = find([
        quote("A", "over", "2.20", market="totals", line="2"),
        quote("B", "under", "2.20", market="totals", line="2"),
    ])
    assert len(result) == 1
    opportunity = result[0]
    assert opportunity.settlement == "refund"
    push = next(item for item in opportunity.scenario_returns if item.name == "total=2")
    assert push.return_amount == Decimal("1000.00")
    assert opportunity.maximum_return == Decimal("1100.00")


def test_quarter_total_recalculates_real_worst_case():
    quotes = [
        quote("A", "over", "2.10", market="totals", line="2.25"),
        quote("B", "under", "2.10", market="totals", line="2.25"),
    ]
    result = find(quotes)
    assert len(result) == 1
    opportunity = result[0]
    assert opportunity.settlement == "scenario"
    assert abs(opportunity.roi_percent - Decimal(10) / 3) < Decimal("0.00000001")
    assert opportunity.minimum_return == Decimal("1033.32")
    assert abs(opportunity.theoretical_profit - Decimal(100) / 3) < Decimal("0.00000001")
    rebased = ArbitrageEngine().rebank(opportunity, Decimal("500"), now=NOW)
    assert sum(stake.amount for stake in rebased.stakes) == Decimal("500.00")
    assert rebased.minimum_return == Decimal("516.66")


def test_half_time_full_time_nine_way_market():
    outcomes = [
        "home_home", "home_draw", "home_away",
        "draw_home", "draw_draw", "draw_away",
        "away_home", "away_draw", "away_away",
    ]
    quotes = [quote(f"Book {index % 3}", outcome, "10.5", market="ht_ft") for index, outcome in enumerate(outcomes)]
    result = find(quotes)
    assert len(result) == 1
    assert len(result[0].stakes) == 9
    assert result[0].settlement == "exclusive"


def test_three_way_team_to_score_and_european_handicap():
    for market, line in [("first_team_to_score", None), ("european_handicap", "-1")]:
        quotes = [
            quote("A", "home", "3.30", market=market, line=line),
            quote("B", "draw" if market == "european_handicap" else "none", "3.30", market=market, line=line),
            quote("C", "away", "3.30", market=market, line=line),
        ]
        result = find(quotes)
        assert len(result) == 1, market
        assert len(result[0].stakes) == 3


def test_unknown_incomplete_market_is_not_guessed():
    assert find([
        quote("A", "0:0", "10", market="correct_score"),
        quote("B", "1:0", "10", market="correct_score"),
    ]) == []

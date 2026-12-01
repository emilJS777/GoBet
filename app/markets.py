from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR
from itertools import combinations

from .models import Quote

D = Decimal
ZERO = D(0)
ONE = D(1)
HALF = D("0.5")

REQUIRED_OUTCOMES: dict[str, tuple[str, ...]] = {
    "moneyline_2way": ("home", "away"),
    "moneyline_3way": ("home", "draw", "away"),
    "totals": ("over", "under"),
    "btts": ("yes", "no"),
    "asian_handicap": ("home", "away"),
    "asian_handicap_rest_of_match": ("home", "away"),
    "european_handicap": ("home", "draw", "away"),
    "draw_no_bet": ("home", "away"),
    "double_chance": ("home_draw", "home_away", "draw_away"),
    "odd_even": ("odd", "even"),
    "first_team_to_score": ("home", "away", "none"),
    "last_team_to_score": ("home", "away", "none"),
    "corners_race": ("home", "away", "neither"),
    "corners_3way": ("over", "under", "exactly"),
    "ht_ft": (
        "home_home", "home_draw", "home_away",
        "draw_home", "draw_draw", "draw_away",
        "away_home", "away_draw", "away_away",
    ),
}


def outcomes_for_market(market: str) -> tuple[str, ...]:
    if market in REQUIRED_OUTCOMES:
        return REQUIRED_OUTCOMES[market]
    if market.startswith("totals_") or market.startswith("team_total_") or market.startswith("player_total_"):
        return ("over", "under")
    if market.startswith("team_to_score_"):
        return ("home", "away", "none")
    if market.startswith("yes_no_"):
        return ("yes", "no")
    return ()


def line_required(market: str) -> bool:
    return market in {"totals", "asian_handicap", "asian_handicap_rest_of_match", "european_handicap", "corners_race", "corners_3way"} or market.startswith(("totals_", "team_total_", "player_total_"))


def is_total_market(market: str) -> bool:
    return market == "totals" or market.startswith(("totals_", "team_total_", "player_total_"))


def needs_scenario(market: str, line: Decimal | None) -> bool:
    if market in {"draw_no_bet", "double_chance"}:
        return True
    if market in {"asian_handicap", "asian_handicap_rest_of_match"} or is_total_market(market):
        # Half lines have no push and are safe for the classic surebet formula.
        return line is None or abs(line) % ONE != HALF
    return False


@dataclass(frozen=True, slots=True)
class Payoff:
    win: Decimal = ZERO
    push: Decimal = ZERO

    def multiplier(self, odds: Decimal) -> Decimal:
        return self.win * odds + self.push


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    payoffs: tuple[Payoff, ...]


WIN = Payoff(win=ONE)
PUSH = Payoff(push=ONE)
LOSE = Payoff()


def _average(payoffs: list[Payoff]) -> Payoff:
    count = D(len(payoffs))
    return Payoff(sum((item.win for item in payoffs), ZERO) / count, sum((item.push for item in payoffs), ZERO) / count)


def _split_line(line: Decimal) -> tuple[Decimal, ...]:
    doubled = line * 2
    if doubled == doubled.to_integral_value():
        return (line,)
    lower = doubled.to_integral_value(rounding=ROUND_FLOOR) / 2
    upper = doubled.to_integral_value(rounding=ROUND_CEILING) / 2
    return (lower, upper)


def _total_payoff(outcome: str, score: int, line: Decimal) -> Payoff:
    if score == line:
        return PUSH
    over_wins = D(score) > line
    if (outcome == "over" and over_wins) or (outcome == "under" and not over_wins):
        return WIN
    return LOSE


def _handicap_payoff(outcome: str, difference: int, line: Decimal) -> Payoff:
    adjusted = D(difference) + line
    if adjusted == 0:
        return PUSH
    home_wins = adjusted > 0
    if (outcome == "home" and home_wins) or (outcome == "away" and not home_wins):
        return WIN
    return LOSE


def _around(value: Decimal) -> set[int]:
    return {
        int(value.to_integral_value(rounding=ROUND_FLOOR)) - 1,
        int(value.to_integral_value(rounding=ROUND_FLOOR)),
        int(value.to_integral_value(rounding=ROUND_CEILING)),
        int(value.to_integral_value(rounding=ROUND_CEILING)) + 1,
    }


def build_scenarios(market: str, line: Decimal | None, quotes: list[Quote]) -> list[Scenario]:
    outcomes = [quote.outcome for quote in quotes]
    if market == "draw_no_bet":
        return [
            Scenario("home", (WIN, LOSE)),
            Scenario("draw", (PUSH, PUSH)),
            Scenario("away", (LOSE, WIN)),
        ]
    if market == "double_chance":
        # Order: 1X, 12, X2. Exactly two selections win in every scenario.
        return [
            Scenario("home", (WIN, WIN, LOSE)),
            Scenario("draw", (WIN, LOSE, WIN)),
            Scenario("away", (LOSE, WIN, WIN)),
        ]
    lines = _split_line(line or ZERO)
    if is_total_market(market):
        scores = sorted({max(0, score) for item in lines for score in _around(item)})
        return [
            Scenario(
                f"total={score}",
                tuple(_average([_total_payoff(outcome, score, item) for item in lines]) for outcome in outcomes),
            )
            for score in scores
        ]
    if market in {"asian_handicap", "asian_handicap_rest_of_match"}:
        differences = sorted({score for item in lines for score in _around(-item)})
        return [
            Scenario(
                f"goal_difference={difference}",
                tuple(_average([_handicap_payoff(outcome, difference, item) for item in lines]) for outcome in outcomes),
            )
            for difference in differences
        ]
    raise ValueError(f"No scenario settlement model for {market}")


def _solve(matrix: list[list[Decimal]], values: list[Decimal]) -> tuple[Decimal, ...] | None:
    size = len(values)
    augmented = [row[:] + [values[index]] for index, row in enumerate(matrix)]
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) < D("1e-20"):
            return None
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        divisor = augmented[column][column]
        augmented[column] = [value / divisor for value in augmented[column]]
        for row in range(size):
            if row == column:
                continue
            factor = augmented[row][column]
            augmented[row] = [augmented[row][index] - factor * augmented[column][index] for index in range(size + 1)]
    return tuple(augmented[row][-1] for row in range(size))


def _returns(amounts: tuple[Decimal, ...], quotes: list[Quote], scenarios: list[Scenario]) -> list[Decimal]:
    return [
        sum((amount * payoff.multiplier(quote.odds) for amount, quote, payoff in zip(amounts, quotes, scenario.payoffs, strict=True)), ZERO)
        for scenario in scenarios
    ]


def optimize_stakes(bank: Decimal, quotes: list[Quote], scenarios: list[Scenario]) -> tuple[tuple[Decimal, ...], list[Decimal]] | None:
    """Exact active-set enumeration for the 2/3-selection max-min payoff LP."""
    count = len(quotes)
    if count not in {2, 3} or not scenarios:
        return None
    candidates: list[tuple[Decimal, ...]] = []
    for support_size in range(1, count + 1):
        for support in combinations(range(count), support_size):
            if support_size == 1:
                amounts = [ZERO] * count
                amounts[support[0]] = bank
                candidates.append(tuple(amounts))
                continue
            for active_scenarios in combinations(range(len(scenarios)), support_size):
                reference = scenarios[active_scenarios[0]]
                matrix: list[list[Decimal]] = [[ONE for _ in support]]
                values = [bank]
                for scenario_index in active_scenarios[1:]:
                    scenario = scenarios[scenario_index]
                    matrix.append([
                        scenario.payoffs[index].multiplier(quotes[index].odds) - reference.payoffs[index].multiplier(quotes[index].odds)
                        for index in support
                    ])
                    values.append(ZERO)
                solution = _solve(matrix, values)
                if solution is None:
                    continue
                amounts = [ZERO] * count
                for index, amount in zip(support, solution, strict=True):
                    amounts[index] = amount
                candidates.append(tuple(amounts))

    best: tuple[tuple[Decimal, ...], list[Decimal]] | None = None
    best_key: tuple[Decimal, Decimal, Decimal] | None = None
    tolerance = D("1e-18")
    for amounts in candidates:
        if any(amount < -tolerance or amount > bank + tolerance for amount in amounts):
            continue
        amounts = tuple(max(ZERO, min(bank, amount)) for amount in amounts)
        if abs(sum(amounts, ZERO) - bank) > D("1e-12"):
            continue
        returns = _returns(amounts, quotes, scenarios)
        minimum = min(returns)
        rounded = tuple(
            (amount / D("0.01")).to_integral_value(rounding=ROUND_FLOOR) * D("0.01")
            for amount in amounts
        )
        # If raw stake amounts are not adjusted to cents, use a zero-floor only
        # for tie-breaking candidates; actual cent allocation happens in the engine.
        if sum(rounded, ZERO) != bank:
            rounded = amounts
        rounded_returns = _returns(rounded, quotes, scenarios)
        balance_penalty = max(abs(amount - bank / count) for amount in amounts)
        # Primary objective: worst-case return. Secondary: keep that guarantee
        # after cent rounding, then prefer the less extreme equivalent portfolio.
        key = (minimum, min(rounded_returns), -balance_penalty)
        if best_key is None or key > best_key:
            best_key = key
            best = (amounts, returns)
    return best


def rounded_scenario_returns(amounts: tuple[Decimal, ...], quotes: list[Quote], scenarios: list[Scenario]) -> list[Decimal]:
    return _returns(amounts, quotes, scenarios)

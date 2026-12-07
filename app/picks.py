"""Express-bet picker: finds the best 'normal' games at Vbet-style boards,
computes combined express odds and the win probability implied by the prices.

Methodology
-----------
* A leg is only allowed when the underlying market has a COMPLETE mutually
  exclusive outcome set (for example full 1X2). Incomplete/exotic boards are
  exactly the kind of "unnatural" lines books open around obscure events, so
  they never enter the pool.
* The bookmaker margin is removed per market: each outcome gets a normalized
  probability ``p_i = (1 / odds_i) / Σ(1 / odds_j)`` over the full set. The
  un-normalized ``1 / odds`` product would carry the house edge into every leg.
* Games are ranked by closeness to the requested target odds (when given),
  then by quote freshness, then by the smallest book overround — a tight
  overround means a mainstream, liquid, normally-priced game instead of a
  protective or arbitrary line.
* Different matches are treated as independent events, so the express win
  probability is the product of the per-leg normalized probabilities.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

from .markets import outcomes_for_market
from .models import Quote

D = Decimal
TWO_PLACES = D("0.01")

# Markets considered "normal" for express construction by default. An explicit
# market parameter overrides this whitelist.
DEFAULT_PICK_MARKETS: tuple[str, ...] = (
    "moneyline_3way", "moneyline_2way", "totals", "btts",
    "draw_no_bet", "double_chance", "asian_handicap", "european_handicap",
)

# Boards above this Σ(1/odds) look protective/arbitrary rather than normal.
# Vbet-type books price mainstream 1X2 around 1.19-1.20, so the default leaves
# headroom above the bookmaker's normal level but still drops odd/exotic lines.
DEFAULT_MAX_OVERROUND = D("1.30")

_OUTCOME_LABELS = {
    "home": "П1", "draw": "X · Ничья", "away": "П2",
    "over": "ТБ", "under": "ТМ", "yes": "Да", "no": "Нет",
    "home_draw": "1X", "home_away": "12", "draw_away": "X2",
    "none": "Никто", "neither": "Никто", "odd": "Нечёт", "even": "Чёт",
    "exactly": "Ровно",
}


def outcome_label_ru(market: str, outcome: str, line: D | None = None) -> str:
    base = _OUTCOME_LABELS.get(outcome, outcome)
    if outcome in {"home", "away"} and "handicap" in market:
        side = "1" if outcome == "home" else "2"
        return f"Фора {side} {'' if line is None else line}"
    if outcome in {"over", "under"} and line is not None:
        return f"{base} {line}"
    return base


def _percent(value: D) -> float:
    return float((value * 100).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


def _odds2(value: D) -> float:
    return float(value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


def _line_key(line: D | None) -> str:
    return "" if line is None else format(line.normalize(), "f")


def pick_express(
    quotes: list[Quote],
    *,
    bookmaker: str | None = None,
    status: str = "any",
    sport: str | None = None,
    market: str | None = None,
    count: int = 5,
    odds_min: D = D("1.01"),
    odds_max: D = D("100"),
    target_odds: D | None = None,
    max_age_seconds: int = 900,
    max_overround: D = DEFAULT_MAX_OVERROUND,
    now: datetime | None = None,
) -> dict:
    """Build an express proposal from live quote rows held in memory."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(seconds=max_age_seconds)
    allowed_markets = {market} if market else set(DEFAULT_PICK_MARKETS)
    book_fold = bookmaker.casefold() if bookmaker else None
    sport_fold = sport.casefold() if sport else None

    def leg_state(quote: Quote) -> str:
        return "live" if quote.starts_at <= now else "prematch"

    # Group quotes into one board market: single source+bookmaker+event, full
    # outcome set, price inside the requested band.
    groups: dict[tuple, list[Quote]] = {}
    for quote in quotes:
        if quote.collected_at < cutoff:
            continue
        if book_fold and quote.bookmaker.casefold() != book_fold:
            continue
        if sport_fold and quote.sport.casefold() != sport_fold:
            continue
        if quote.market not in allowed_markets:
            continue
        key = (
            quote.source, quote.bookmaker, quote.source_event_id,
            quote.market, quote.period, _line_key(quote.line),
        )
        groups.setdefault(key, []).append(quote)

    candidates: list[dict] = []
    events_scanned = 0
    for key, board_quotes in groups.items():
        source, maker, event_id, board_market, period, line_key = key
        required = outcomes_for_market(board_market)
        if not required:
            continue
        by_outcome = {quote.outcome: quote for quote in board_quotes}
        if not set(required) <= set(by_outcome):
            # Missing an outcome: incomplete/unsettled board -> skip entirely.
            continue
        events_scanned += 1
        # Deduplicate by outcome first: a repeated row must not inflate the margin.
        overround = sum((D(1) / quote.odds for quote in by_outcome.values()), D(0))
        if overround > max_overround:
            continue  # protective/arbitrary pricing, not a normal game
        for outcome in required:
            quote = by_outcome[outcome]
            if not (odds_min <= quote.odds <= odds_max):
                continue
            state = leg_state(quote)
            if status != "any" and state != status:
                continue
            fair_probability = (D(1) / quote.odds) / overround
            distance = abs(quote.odds - target_odds) if target_odds else D(0)
            candidates.append({
                "quote": quote,
                "event_key": (maker.casefold(), event_id),
                "state": state,
                "overround": overround,
                "fair_probability": fair_probability,
                "distance": distance,
                "age_seconds": max(0, int((now - quote.collected_at).total_seconds())),
            })

    # Best candidate per (event, market-quality) first, then greedy selection
    # of distinct events. Ranking: target proximity (or lowest odds when no
    # target given), freshest quote, tightest book margin.
    candidates.sort(key=lambda item: (
        item["distance"] if target_odds else item["quote"].odds,
        item["age_seconds"],
        item["overround"],
        str(item["event_key"]),
        item["quote"].outcome,
    ))
    seen_events: set[tuple[str, str]] = set()
    selected: list[dict] = []
    alternatives: list[dict] = []
    for item in candidates:
        if item["event_key"] in seen_events:
            alternatives.append(item)
            continue
        if len(selected) < count:
            seen_events.add(item["event_key"])
            selected.append(item)
        else:
            alternatives.append(item)

    filters_echo = {
        "bookmaker": bookmaker, "status": status, "sport": sport, "market": market,
        "count": count, "odds_min": _odds2(odds_min), "odds_max": _odds2(odds_max),
        "target_odds": None if target_odds is None else _odds2(target_odds),
        "max_age_seconds": max_age_seconds, "max_overround": float(max_overround),
    }
    notes = [
        "Вероятности нормализованы внутри полного набора исходов каждого матча — маржа букмекера исключена из каждой ноги.",
        "Разные матчи считаются независимыми событиями, поэтому вероятности экспресса перемножаются.",
        "Ожидаемая доходность (EV) показывает матожидание на 1 единицу ставки при честных вероятностях; она отрицательна из-за маржи каждой ноги.",
        "Коэффициенты могут измениться до размещения ставки — проверяйте их на сайте букмекера по ссылке в ноге.",
    ]
    base = {
        "requested_count": count,
        "selected_count": len(selected),
        "events_scanned": events_scanned,
        "candidates_considered": len(candidates),
        "filters": filters_echo,
        "notes": notes,
        "generated_at": now.isoformat(),
    }
    if not candidates:
        return {**base, "status": "no_candidates", "summary": None, "legs": [],
                "available_alternatives": []}

    total_odds = D(1)
    fair_probability = D(1)
    implied_probability = D(1)
    legs = []
    for item in selected:
        quote: Quote = item["quote"]
        total_odds *= quote.odds
        fair_probability *= item["fair_probability"]
        implied_probability *= D(1) / quote.odds
        legs.append(_serialize_leg(item))

    # Totals are computed for whatever was found, so a partial pick still
    # answers "what does this express pay and how likely is it".
    summary = {
        "legs": len(legs),
        "requested_legs": count,
        "complete": True,
        "total_odds": _odds2(total_odds),
        "win_probability_percent": _percent(fair_probability),
        "implied_probability_percent": _percent(implied_probability),
        "expected_value_percent": _percent(fair_probability * total_odds - D(1)),
        "payout_per_100": _odds2(total_odds * 100),
    }
    if len(selected) < count:
        # Honest partial result: show the numbers plus what is missing.
        summary["complete"] = False
        return {
            **base, "status": "insufficient", "summary": summary, "legs": legs,
            "short_by": count - len(selected),
            "available_alternatives": [_serialize_alternative(item) for item in alternatives[:20]],
        }

    return {
        **base, "status": "ok", "summary": summary, "legs": legs,
        "available_alternatives": [_serialize_alternative(item) for item in alternatives[:20]],
    }


def _serialize_leg(item: dict) -> dict:
    quote: Quote = item["quote"]
    return {
        "bookmaker": quote.bookmaker,
        "source": quote.source,
        "sport": quote.sport,
        "league": quote.league,
        "home_team": quote.home_team,
        "away_team": quote.away_team,
        "starts_at": quote.starts_at.astimezone(UTC).isoformat(),
        "is_live": item["state"] == "live",
        "market": quote.market,
        "period": quote.period,
        "line": None if quote.line is None else float(quote.line),
        "outcome": quote.outcome,
        "outcome_label": outcome_label_ru(quote.market, quote.outcome, quote.line),
        "odds": float(quote.odds),
        "fair_probability_percent": _percent(item["fair_probability"]),
        "overround_percent": _percent(item["overround"]),
        "collected_at": quote.collected_at.astimezone(UTC).isoformat(),
        "age_seconds": item["age_seconds"],
        "url": quote.url,
    }


def _serialize_alternative(item: dict) -> dict:
    quote: Quote = item["quote"]
    return {
        "bookmaker": quote.bookmaker,
        "home_team": quote.home_team,
        "away_team": quote.away_team,
        "league": quote.league,
        "starts_at": quote.starts_at.astimezone(UTC).isoformat(),
        "is_live": item["state"] == "live",
        "outcome_label": outcome_label_ru(quote.market, quote.outcome, quote.line),
        "odds": float(quote.odds),
        "url": quote.url,
    }

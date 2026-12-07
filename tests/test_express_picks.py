import tempfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import Quote
from app.picks import DEFAULT_MAX_OVERROUND, pick_express

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def make_quote(
    *,
    bookmaker: str = "Vbet",
    event_id: str = "1",
    sport: str = "soccer",
    league: str = "Premier League",
    home: str = "Home",
    away: str = "Away",
    starts_at: datetime | None = None,
    market: str = "moneyline_3way",
    outcome: str = "home",
    odds: str,
    line: Decimal | None = None,
    collected_minutes_ago: int = 5,
    url: str = "https://www.vbet.fr/paris-sportifs/match/Soccer/England/1/1",
) -> Quote:
    return Quote(
        source="vbet", bookmaker=bookmaker, source_event_id=event_id,
        sport=sport, league=league, home_team=home, away_team=away,
        starts_at=starts_at or (NOW + timedelta(hours=3)),
        market=market, outcome=outcome, odds=Decimal(odds), line=line,
        period="full_time", collected_at=NOW - timedelta(minutes=collected_minutes_ago),
        url=url,
    )


def full_1x2(event_id: str, home_odds: str, draw_odds: str, away_odds: str, **kwargs) -> list[Quote]:
    return [
        make_quote(event_id=event_id, outcome="home", odds=home_odds, **kwargs),
        make_quote(event_id=event_id, outcome="draw", odds=draw_odds, **kwargs),
        make_quote(event_id=event_id, outcome="away", odds=away_odds, **kwargs),
    ]


NORMAL_GAMES = {
    "e1": ("1.10", "8.00", "15.00"),
    "e2": ("1.08", "9.00", "16.00"),
    "e3": ("1.12", "7.50", "14.00"),
    "e4": ("1.09", "8.50", "15.50"),
    "e5": ("1.11", "8.00", "14.50"),
}


def five_normal_games() -> list[Quote]:
    quotes: list[Quote] = []
    for index, (event_id, (h, d, a)) in enumerate(NORMAL_GAMES.items()):
        quotes += full_1x2(
            event_id, h, d, a,
            home=f"Team {index}1", away=f"Team {index}2",
            url=f"https://www.vbet.fr/paris-sportifs/match/Soccer/England/900/{event_id}",
        )
    return quotes


def test_express_ok_total_probability_and_links():
    result = pick_express(five_normal_games(), count=5, now=NOW)
    assert result["status"] == "ok"
    assert result["selected_count"] == 5
    legs = result["legs"]
    assert len({leg["source_event_id"] if "source_event_id" in leg else leg["url"] for leg in legs}) == 5
    assert all(leg["url"].startswith("https://www.vbet.fr/") for leg in legs)
    assert all(leg["is_live"] is False for leg in legs)

    expected_total = Decimal("1")
    expected_fair = Decimal("1")
    for _, (h, d, a) in NORMAL_GAMES.items():
        overround = sum((Decimal(1) / Decimal(x) for x in (h, d, a)), Decimal(0))
        chosen = Decimal(h)  # lowest odds wins ranking without target
        expected_total *= chosen
        expected_fair *= (Decimal(1) / chosen) / overround
    assert result["summary"]["total_odds"] == round(float(expected_total.quantize(Decimal("0.01"))), 2)
    assert abs(result["summary"]["win_probability_percent"] - float((expected_fair * 100).quantize(Decimal("0.01")))) < 0.011
    assert result["summary"]["expected_value_percent"] < 0
    payout = round(float((expected_total * 100).quantize(Decimal("0.01"))), 2)
    assert result["summary"]["payout_per_100"] == payout
    # Independent matches: implied probability of the express equals 1/total.
    assert abs(result["summary"]["implied_probability_percent"] - float((Decimal(1) / expected_total * 100).quantize(Decimal("0.01")))) < 0.02


def test_express_insufficient_reports_partial_legs_and_alternatives():
    quotes = five_normal_games()[:9]  # three complete boards only
    result = pick_express(quotes, count=5, now=NOW)
    assert result["status"] == "insufficient"
    assert result["selected_count"] == 3
    assert result["short_by"] == 2
    assert len(result["legs"]) == 3
    # Partial picks still answer the totals question.
    summary = result["summary"]
    assert summary is not None
    assert summary["complete"] is False
    assert summary["legs"] == 3 and summary["requested_legs"] == 5
    expected_total = Decimal("1")
    for _, (h, _d, _a) in list(NORMAL_GAMES.items())[:3]:
        expected_total *= Decimal(h)
    assert summary["total_odds"] == round(float(expected_total.quantize(Decimal("0.01"))), 2)


def test_express_alternatives_hold_duplicate_event_outcomes():
    quotes = five_normal_games()
    # Give the second-best outcome of an already selected event as an extra row.
    quotes.append(make_quote(event_id="e1", outcome="draw", odds="8.00"))
    result = pick_express(quotes, count=5, now=NOW)
    assert result["status"] == "ok"
    assert any(alt["outcome_label"] for alt in result["available_alternatives"])


def test_incomplete_board_is_never_a_leg():
    quotes = five_normal_games()
    quotes = [quote for quote in quotes if not (quote.source_event_id == "e1" and quote.outcome == "draw")]
    result = pick_express(quotes, count=5, now=NOW)
    assert result["status"] == "insufficient"
    assert result["selected_count"] == 4
    assert all(leg["home_team"] != "Team 01" or leg["away_team"] != "Team 012" for leg in result["legs"])


def test_high_margin_board_is_filtered_as_unnatural():
    protected = full_1x2("px", "1.02", "4.00", "9.00")  # overround ~1.34 > default cap
    result = pick_express(five_normal_games() + protected, count=5, now=NOW)
    assert result["status"] == "ok"  # protected board simply never enters
    relaxed = pick_express(protected, count=2, now=NOW, max_overround=DEFAULT_MAX_OVERROUND)
    assert relaxed["status"] == "no_candidates"
    accepted = pick_express(protected, count=2, now=NOW, max_overround=Decimal("1.40"))
    assert accepted["status"] == "insufficient" and accepted["selected_count"] == 1


def test_status_split_live_vs_prematch():
    live_start = NOW - timedelta(minutes=20)
    quotes = five_normal_games()
    quotes += full_1x2(
        "live1", "1.07", "9.50", "17.00",
        home="Live Home", away="Live Away", starts_at=live_start,
        url="https://www.vbet.fr/paris-sportifs/match/Soccer/Ukraine/302/live1",
    )
    quotes += full_1x2(
        "live2", "1.13", "7.00", "13.00",
        home="Live Two", away="Live Three", starts_at=live_start,
        url="https://www.vbet.fr/paris-sportifs/match/Soccer/Ukraine/302/live2",
    )
    live_only = pick_express(quotes, count=2, status="live", now=NOW)
    assert live_only["status"] == "ok"
    assert len(live_only["legs"]) == 2
    assert all(leg["is_live"] for leg in live_only["legs"])
    assert {leg["home_team"] for leg in live_only["legs"]} == {"Live Home", "Live Two"}

    prematch_only = pick_express(quotes, count=5, status="prematch", now=NOW)
    assert prematch_only["status"] == "ok"
    assert all(not leg["is_live"] for leg in prematch_only["legs"])


def test_stale_quotes_are_ignored():
    quotes = five_normal_games()
    stale = full_1x2("old", "1.10", "8.00", "15.00", collected_minutes_ago=120)
    result = pick_express(quotes + stale, count=5, now=NOW, max_age_seconds=900)
    assert result["status"] == "ok"
    assert all(url_post.split("/")[-1] != "old" for url_post in [leg["url"] for leg in result["legs"]])


def test_bookmaker_market_and_target_filters():
    quotes = five_normal_games()
    quotes += full_1x2(
        "other", "1.05", "9.00", "18.00", bookmaker="1xbet",
        url="https://example.com/other",
    )
    quotes += [
        make_quote(event_id="totals1", market="totals", outcome="over", odds="1.90", line=Decimal("2.5")),
        make_quote(event_id="totals1", market="totals", outcome="under", odds="1.90", line=Decimal("2.5")),
        make_quote(event_id="totals2", market="totals", outcome="over", odds="1.85", line=Decimal("3.5"), home="Totals H", away="Totals A"),
        make_quote(event_id="totals2", market="totals", outcome="under", odds="1.95", line=Decimal("3.5"), home="Totals H", away="Totals A"),
    ]
    scoped = pick_express(quotes, count=5, bookmaker="Vbet", now=NOW)
    assert all(leg["bookmaker"] == "Vbet" for leg in scoped["legs"])

    totals_only = pick_express(quotes, count=2, market="totals", now=NOW)
    assert totals_only["status"] == "ok"
    assert all(leg["market"] == "totals" for leg in totals_only["legs"])

    ranged = pick_express(five_normal_games(), count=3, odds_min=Decimal("1.08"), odds_max=Decimal("1.11"), now=NOW)
    assert ranged["status"] == "ok"
    assert all(Decimal("1.08") <= Decimal(str(leg["odds"])) <= Decimal("1.11") for leg in ranged["legs"])

    targeted = pick_express(five_normal_games(), count=2, target_odds=Decimal("1.11"), now=NOW)
    assert targeted["status"] == "ok"
    assert min(abs(Decimal(str(leg["odds"])) - Decimal("1.11")) for leg in targeted["legs"]) == Decimal("0")


def api_client(tmp_path):
    values = {
        "database_path": str(tmp_path / "express.db"),
        "demo_autoload": True,
        "max_quote_age_seconds": 300,
    }
    return TestClient(create_app(Settings(**values)))


def test_api_express_picks_with_demo_data(tmp_path):
    with api_client(tmp_path) as client:
        response = client.get("/api/v1/express-picks", params={"bookmaker": "DemoBook AM", "count": 2})
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ok"
        assert payload["summary"]["legs"] == 2
        assert payload["summary"]["total_odds"] > 1
        assert 0 < payload["summary"]["win_probability_percent"] < 100
        assert payload["summary"]["expected_value_percent"] < 0
        for leg in payload["legs"]:
            assert leg["odds"] > 1
            assert isinstance(leg["outcome_label"], str)


def test_api_express_picks_validation_and_defaults(tmp_path):
    with api_client(tmp_path) as client:
        assert client.get("/api/v1/express-picks", params={"count": 1}).status_code == 422
        assert client.get("/api/v1/express-picks", params={"status": "banana"}).status_code == 422
        bad_range = client.get("/api/v1/express-picks", params={"odds_min": "2", "odds_max": "1.5"})
        assert bad_range.status_code == 422
        default_book = client.get("/api/v1/express-picks")
        assert default_book.status_code == 200
        body = default_book.json()
        assert body["filters"]["bookmaker"] == "Vbet"
        assert body["status"] in {"ok", "insufficient", "no_candidates"}

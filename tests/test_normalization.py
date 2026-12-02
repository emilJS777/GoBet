from datetime import timedelta
from decimal import Decimal

from dataclasses import replace

from app.normalization import group_events, normalize_outcome, normalize_sport, normalize_team
from test_arbitrage import NOW, START, quote


def test_team_and_outcome_normalization():
    assert normalize_team("  FC Barcelona ") == "barcelona"
    assert normalize_team("Real Madrid CF") == "real madrid"
    assert normalize_outcome("X") == "draw"
    assert normalize_outcome("Home_Win") == "home"


def test_event_matcher_combines_fc_variant_and_close_start_time():
    first = quote("A", "home", "2.1", home="FC Alpha", away="Beta")
    second = quote(
        "B", "away", "2.1", home="Alpha", away="Beta",
        starts_at=START + timedelta(minutes=4),
    )
    groups = group_events([first, second])
    assert len(groups) == 1
    assert len(groups[0].quotes) == 2


def test_event_matcher_does_not_swap_home_and_away():
    first = quote("A", "home", "2.1", home="Alpha", away="Beta")
    second = quote("B", "away", "2.1", home="Beta", away="Alpha")
    assert len(group_events([first, second])) == 2


def test_unicode_team_names_and_cross_provider_sport_aliases():
    assert normalize_team("Պյունիկ") == "պյունիկ"
    assert normalize_team("Арарат-Армения") == "арарат армения"
    assert normalize_sport("football") == "soccer"
    assert normalize_sport("soccer_epl") == "soccer"
    first = quote("A", "home", "2.1", home="Պյունիկ", away="Արարատ")
    second = replace(quote("B", "away", "2.1", home="Պյունիկ", away="Արարատ"), sport="football")
    assert len(group_events([first, second])) == 1


def test_event_matcher_never_merges_different_numeric_team_names():
    first = quote("A", "home", "2.1", home="Team 1 A", away="Team 1 B")
    second = quote("B", "away", "2.1", home="Team 11 A", away="Team 11 B")
    groups = group_events([first, second])
    assert len(groups) == 2


def test_club_prefix_and_curated_event_aliases():
    pairs = [
        ("AFC Bournemouth", "Bournemouth"),
        ("Barcelone", "Barcelona"),
        ("Ipswich", "Ipswich Town"),
        ("Hertha Berlin", "Hertha BSC"),
        ("Inter Milano", "Inter Milan"),
        ("Genoa CFC", "Genoa"),
        ("Dynamo Dresden", "SG Dynamo Dresden"),
        ("Stuttgart", "VfB Stuttgart"),
        ("Tottenham", "Tottenham Hotspur"),
        ("Hull", "Hull City"),
    ]
    for left, right in pairs:
        assert normalize_team(left) == normalize_team(right), (left, right)

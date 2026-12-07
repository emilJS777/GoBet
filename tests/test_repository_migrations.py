import sqlite3

from app.repository import QuoteRepository
from test_arbitrage import quote


def test_softlabs_market_swap_migration_deletes_only_affected_rows_once(tmp_path):
    path = str(tmp_path / "migration.db")
    repository = QuoteRepository(path)
    repository.replace_source_quotes("vave", [
        quote("Vave", "yes", "1.94", market="btts", source="vave"),
        quote("Vave", "odd", "1.94", market="odd_even", source="vave"),
        quote("Vave", "home", "2.1", market="h2h", source="vave"),
        quote("Vave", "home_or_draw", "1.4", market="double_chance", source="vave"),
        quote("Vave", "home", "2.1", market="moneyline_3way", source="vave"),
    ])
    repository.replace_source_quotes("cloudbet-public", [
        quote("Cloudbet", "no", "2.25", market="btts", source="cloudbet-public"),
    ])
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version = 0")

    migrated = QuoteRepository(path)
    remaining = migrated.all_quotes()
    assert len(remaining) == 2
    assert {(item.source, item.market) for item in remaining} == {
        ("vave", "moneyline_3way"), ("cloudbet-public", "btts"),
    }

    migrated.upsert_quotes([quote("Vave", "yes", "1.65", market="btts", source="vave")])
    reopened = QuoteRepository(path)
    assert any(item.source == "vave" and item.market == "btts" and str(item.odds) == "1.65" for item in reopened.all_quotes())
    migrated.upsert_quotes([quote("Vave", "home_draw", "1.4", market="double_chance", source="vave")])
    reopened = QuoteRepository(path)
    assert any(item.source == "vave" and item.market == "double_chance" and item.outcome == "home_draw" for item in reopened.all_quotes())
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3


def test_vbet_legacy_url_migration_drops_only_stale_links(tmp_path):
    from app.repository import QuoteRepository as Repo

    path = str(tmp_path / "vbet_migration.db")
    repository = Repo(path)
    legacy_fr = quote("Vbet", "home", "1.5", market="moneyline_3way", source="vbet")
    object.__setattr__(legacy_fr, "url", "https://www.vbet.fr/paris-sportifs/match/Soccer/England/538/111")
    legacy_am = quote("Vbet", "draw", "3.5", market="moneyline_3way", source="vbet")
    object.__setattr__(legacy_am, "url", "https://www.vbet.am/hy/sports/match/Soccer/Europe/566/222")
    current = quote("Vbet", "away", "4.5", market="moneyline_3way", source="vbet")
    object.__setattr__(current, "url", "https://www.vbet.am/hy/sports/pre-match/event-view/Soccer/Europe/566-uefa-champions-league/333")
    dazn_kept = quote("DAZN Bet", "home", "1.6", market="moneyline_3way", source="daznbet")
    object.__setattr__(dazn_kept, "url", "https://www.daznbet.fr/sports/match/Soccer/England/538/444")
    repository.replace_source_quotes("vbet", [legacy_fr, legacy_am, current])
    repository.replace_source_quotes("daznbet", [dazn_kept])
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version = 2")

    migrated = QuoteRepository(path)
    remaining = {(item.source, item.url) for item in migrated.all_quotes()}
    assert remaining == {
        ("vbet", "https://www.vbet.am/hy/sports/pre-match/event-view/Soccer/Europe/566-uefa-champions-league/333"),
        ("daznbet", "https://www.daznbet.fr/sports/match/Soccer/England/538/444"),
    }
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3

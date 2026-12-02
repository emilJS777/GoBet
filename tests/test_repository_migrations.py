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
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2

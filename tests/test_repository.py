from datetime import timedelta

from app.repository import QuoteRepository
from test_arbitrage import NOW, quote


def test_source_replacement_removes_markets_absent_from_new_snapshot(tmp_path):
    repository = QuoteRepository(str(tmp_path / "repository.db"))
    first = quote("A", "home", "2.10", source="feed")
    second = quote("B", "away", "2.10", source="feed")
    repository.replace_source_quotes("feed", [first, second])
    assert repository.quote_count() == 2
    repository.replace_source_quotes("feed", [first])
    remaining = repository.all_quotes()
    assert len(remaining) == 1
    assert remaining[0].bookmaker == "A"
    assert repository.source_states()["feed"]["quote_count"] == 1


def test_source_error_preserves_last_valid_snapshot(tmp_path):
    repository = QuoteRepository(str(tmp_path / "repository.db"))
    repository.replace_source_quotes("feed", [quote("A", "home", "2.10", source="feed")])
    repository.record_source_error("feed", "Provider unavailable")
    assert repository.quote_count() == 1
    state = repository.source_states()["feed"]
    assert state["status"] == "error"
    assert state["quote_count"] == 1
    assert state["error"] == "Provider unavailable"

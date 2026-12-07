from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def client_for(tmp_path, **overrides):
    values = {
        "database_path": str(tmp_path / "api.db"),
        "demo_autoload": True,
        "max_quote_age_seconds": 300,
    }
    values.update(overrides)
    return TestClient(create_app(Settings(**values)))


def test_health_events_and_opportunities(tmp_path):
    with client_for(tmp_path) as client:
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.headers["cache-control"] == "no-store"
        assert health.json()["quote_count"] == 21
        assert health.json()["event_count"] == 4
        assert health.json()["live_sources_enabled"] is False

        response = client.get("/api/v1/opportunities", params={"bank": 1000})
        assert response.status_code == 200
        payload = response.json()
        assert payload["count"] == 3
        assert payload["items"][0]["roi_percent"] >= payload["items"][-1]["roi_percent"]
        for opportunity in payload["items"]:
            assert opportunity["is_demo"] is True
            assert len(opportunity["legs"]) >= 2
            assert round(sum(leg["stake"] for leg in opportunity["legs"]), 2) == 1000
            assert all(leg["payout"] > 0 for leg in opportunity["legs"])

        events = client.get("/api/v1/events").json()
        assert events["count"] == 4
        bookmakers = client.get("/api/v1/bookmakers").json()
        assert bookmakers["count"] == 3
        assert all(item["is_demo"] for item in bookmakers["items"])


def test_roi_sport_and_bank_filters(tmp_path):
    with client_for(tmp_path) as client:
        assert client.get("/api/v1/opportunities", params={"min_roi": 99}).json()["count"] == 0
        basketball = client.get("/api/v1/opportunities", params={"sport": "basketball", "bank": 500})
        assert basketball.status_code == 200
        assert basketball.json()["count"] == 1
        assert basketball.json()["filters"]["bank"] == 500
        assert sum(leg["stake"] for leg in basketball.json()["items"][0]["legs"]) == 500


def test_root_and_refresh_errors(tmp_path):
    with client_for(tmp_path) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert "GoBet" in root.text
        assert root.headers["x-content-type-options"] == "nosniff"
        # The UI shell must revalidate so deploys reach browsers without Ctrl+F5.
        assert root.headers["cache-control"] == "no-cache"
        asset = client.get("/static/app.js")
        assert asset.status_code == 200
        assert asset.headers["cache-control"] == "no-cache"
        assert client.post("/api/v1/refresh/not-found").status_code == 404
        refreshed = client.post("/api/v1/refresh/demo")
        assert refreshed.status_code == 200
        assert refreshed.json()[0]["status"] == "ok"


def test_ingest_requires_and_checks_token(tmp_path):
    with client_for(tmp_path, demo_autoload=False, ingest_token="secret") as client:
        now = datetime.now(UTC)
        base = {
            "source_event_id": "external-1",
            "sport": "tennis",
            "league": "Licensed feed",
            "home_team": "Player A",
            "away_team": "Player B",
            "starts_at": (now + timedelta(hours=2)).isoformat(),
            "market": "moneyline_2way",
            "collected_at": now.isoformat(),
        }
        quotes = [
            {**base, "bookmaker": "Feed A", "outcome": "home", "odds": "2.10"},
            {**base, "bookmaker": "Feed B", "outcome": "away", "odds": "2.10"},
        ]
        assert client.post("/api/v1/sources/armenia-feed/quotes", json=quotes).status_code == 401
        response = client.post(
            "/api/v1/sources/armenia-feed/quotes",
            json=quotes,
            headers={"X-Ingest-Token": "secret"},
        )
        assert response.status_code == 200
        assert response.json()["quote_count"] == 2
        opportunities = client.get("/api/v1/opportunities").json()
        assert opportunities["count"] == 1
        assert opportunities["items"][0]["is_demo"] is False


def test_invalid_incomplete_or_naive_quote_is_rejected(tmp_path):
    with client_for(tmp_path, demo_autoload=False, ingest_token="secret") as client:
        payload = [{
            "bookmaker": "Feed A",
            "source_event_id": "external-1",
            "sport": "soccer",
            "league": "Feed",
            "home_team": "A",
            "away_team": "B",
            "starts_at": "2027-01-01T12:00:00",
            "market": "moneyline_3way",
            "outcome": "home",
            "odds": 2.1,
        }]
        response = client.post(
            "/api/v1/sources/feed/quotes",
            json=payload,
            headers={"X-Ingest-Token": "secret"},
        )
        assert response.status_code == 422


def test_incremental_ingest_pushes_websocket_update(tmp_path):
    with client_for(tmp_path, demo_autoload=False, ingest_token="secret") as client:
        now = datetime.now(UTC)
        base = {
            "source_event_id": "stream-1",
            "sport": "tennis",
            "league": "Live feed",
            "home_team": "Player A",
            "away_team": "Player B",
            "starts_at": (now + timedelta(hours=2)).isoformat(),
            "market": "moneyline_2way",
            "collected_at": now.isoformat(),
        }
        with client.websocket_connect("/api/v1/stream") as websocket:
            assert websocket.receive_json()["type"] == "snapshot"
            for bookmaker, outcome in [("Feed A", "home"), ("Feed B", "away")]:
                response = client.post(
                    "/api/v1/sources/live-feed/quotes:incremental",
                    json=[{**base, "bookmaker": bookmaker, "outcome": outcome, "odds": "2.10"}],
                    headers={"X-Ingest-Token": "secret"},
                )
                assert response.status_code == 200
                update = websocket.receive_json()
                assert update["type"] == "opportunities_changed"
                assert update["affected_markets"] == 1
            assert client.get("/api/v1/opportunities").json()["count"] == 1


def test_latest_quotes_exposes_real_quote_fields(tmp_path):
    with client_for(tmp_path) as client:
        response = client.get("/api/v1/quotes", params={"market": "moneyline_3way", "limit": 5})
        assert response.status_code == 200
        payload = response.json()
        assert payload["count"] == 5
        first = payload["items"][0]
        assert first["bookmaker"].startswith("DemoBook")
        assert first["home_team"]
        assert first["away_team"]
        assert first["odds"] > 1
        assert first["market"] == "moneyline_3way"
        assert first["is_demo"] is True

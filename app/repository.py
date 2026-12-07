from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Iterable

from .models import Board, Quote, quote_key


class QuoteRepository:
    def __init__(self, database_path: str):
        self.database_path = database_path
        if database_path != ":memory:":
            Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS quotes (
                    source TEXT NOT NULL,
                    bookmaker TEXT NOT NULL,
                    source_event_id TEXT NOT NULL,
                    sport TEXT NOT NULL,
                    league TEXT NOT NULL,
                    home_team TEXT NOT NULL,
                    away_team TEXT NOT NULL,
                    starts_at TEXT NOT NULL,
                    market TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    odds TEXT NOT NULL,
                    line TEXT NOT NULL DEFAULT '',
                    period TEXT NOT NULL,
                    collected_at TEXT NOT NULL,
                    url TEXT,
                    PRIMARY KEY (
                        source, bookmaker, source_event_id, market,
                        outcome, period, line
                    )
                );
                CREATE INDEX IF NOT EXISTS idx_quotes_collected_at
                    ON quotes(collected_at);
                CREATE TABLE IF NOT EXISTS source_runs (
                    source TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    quote_count INTEGER NOT NULL DEFAULT 0,
                    error TEXT
                );
                CREATE TABLE IF NOT EXISTS raw_snapshots (
                    source TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (source, endpoint)
                );
                """
            )
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version < 1:
                # Softlabs 503 is Odd/Even and 589 is BTTS. Older releases swapped
                # these two markets, so those persisted rows cannot be trusted.
                connection.execute(
                    """
                    DELETE FROM quotes
                    WHERE source IN (
                        'vave', 'ivibet', 'national-casino', 'bizzo',
                        'hellspin', 'slotsgem', 'dragonslots'
                    ) AND market IN ('btts', 'odd_even')
                    """
                )
                connection.execute("PRAGMA user_version = 1")
            if version < 2:
                # Older Softlabs releases also used a separate h2h market and
                # non-canonical Double Chance outcomes, blocking cross-book scans.
                connection.execute(
                    """
                    DELETE FROM quotes
                    WHERE source IN (
                        'vave', 'ivibet', 'national-casino', 'bizzo',
                        'hellspin', 'slotsgem', 'dragonslots'
                    ) AND market IN ('h2h', 'double_chance')
                    """
                )
                connection.execute("PRAGMA user_version = 2")

            if version < 3:
                # The Vbet collector migrated from the French storefront to
                # vbet.am event-view deep links. Rows still carrying legacy
                # /sports/match or paris-sportifs URLs point at pages that no
                # longer resolve, so they are dropped and refetched in the new
                # shape on the next poll.
                connection.execute(
                    """
                    DELETE FROM quotes
                    WHERE source = 'vbet' AND (
                        url LIKE '%/paris-sportifs/match/%'
                        OR url LIKE '%vbet.am/hy/sports/match/%'
                    )
                    """
                )
                connection.execute("PRAGMA user_version = 3")

    @staticmethod
    def _values(quote: Quote) -> tuple[str, ...]:
        return (
            quote.source,
            quote.bookmaker,
            quote.source_event_id,
            quote.sport,
            quote.league,
            quote.home_team,
            quote.away_team,
            quote.starts_at.astimezone(UTC).isoformat(),
            quote.market,
            quote.outcome,
            format(quote.odds, "f"),
            "" if quote.line is None else format(quote.line, "f"),
            quote.period,
            quote.collected_at.astimezone(UTC).isoformat(),
            quote.url,
        )

    def replace_source_quotes(self, source: str, quotes: Iterable[Quote]) -> int:
        values = [self._values(quote) for quote in quotes]
        finished_at = datetime.now(UTC).isoformat()
        with self._connect() as connection:
            connection.execute("DELETE FROM quotes WHERE source = ?", (source,))
            connection.executemany(
                """
                INSERT INTO quotes (
                    source, bookmaker, source_event_id, sport, league,
                    home_team, away_team, starts_at, market, outcome, odds,
                    line, period, collected_at, url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                values,
            )
            connection.execute(
                """
                INSERT INTO source_runs(source, status, finished_at, quote_count, error)
                VALUES (?, 'ok', ?, ?, NULL)
                ON CONFLICT(source) DO UPDATE SET
                    status = excluded.status,
                    finished_at = excluded.finished_at,
                    quote_count = excluded.quote_count,
                    error = NULL
                """,
                (source, finished_at, len(values)),
            )
        return len(values)

    def save_raw_snapshot(self, source: str, endpoint: str, payload: dict | list) -> None:
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO raw_snapshots(source, endpoint, received_at, payload)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(source, endpoint) DO UPDATE SET
                    received_at = excluded.received_at, payload = excluded.payload
                """,
                (source, endpoint, datetime.now(UTC).isoformat(), serialized),
            )

    def raw_snapshot_status(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT source, endpoint, received_at, LENGTH(payload) AS payload_bytes FROM raw_snapshots ORDER BY source, endpoint"
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_source(self, source: str) -> int:
        with self._connect() as connection:
            deleted = connection.execute("DELETE FROM quotes WHERE source = ?", (source,)).rowcount
            connection.execute("DELETE FROM source_runs WHERE source = ?", (source,))
            connection.execute("DELETE FROM raw_snapshots WHERE source = ?", (source,))
        return deleted

    def record_source_error(self, source: str, error: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO source_runs(source, status, finished_at, quote_count, error)
                VALUES (?, 'error', ?, 0, ?)
                ON CONFLICT(source) DO UPDATE SET
                    status = 'error', finished_at = excluded.finished_at,
                    error = excluded.error
                """,
                (source, datetime.now(UTC).isoformat(), error[:1000]),
            )


    @staticmethod
    def _insert_sql() -> str:
        return """
            INSERT INTO quotes (
                source, bookmaker, source_event_id, sport, league,
                home_team, away_team, starts_at, market, outcome, odds,
                line, period, collected_at, url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """

    def upsert_quotes(self, quotes: Iterable[Quote]) -> int:
        values = [self._values(quote) for quote in quotes]
        with self._connect() as connection:
            connection.executemany(
                self._insert_sql() + """
                    ON CONFLICT(source, bookmaker, source_event_id, market, outcome, period, line)
                    DO UPDATE SET
                        sport = excluded.sport, league = excluded.league,
                        home_team = excluded.home_team, away_team = excluded.away_team,
                        starts_at = excluded.starts_at, odds = excluded.odds,
                        collected_at = excluded.collected_at, url = excluded.url
                    WHERE excluded.collected_at >= quotes.collected_at
                """,
                values,
            )
        return len(values)

    def replace_boards(self, boards: dict[Board, list[Quote]]) -> int:
        """Replace complete event+bookmaker boards in one transaction."""
        count = 0
        with self._connect() as connection:
            for board, quotes in boards.items():
                connection.execute(
                    "DELETE FROM quotes WHERE source = ? AND bookmaker = ? AND source_event_id = ?",
                    (board.source, board.bookmaker, board.source_event_id),
                )
                values = [self._values(quote) for quote in quotes]
                connection.executemany(self._insert_sql(), values)
                count += len(values)
        return count

    def prune_source(self, source: str, keep_keys: set[tuple[str, ...]]) -> int:
        """Delete only rows absent from a completed snapshot, never block early batches."""
        deleted = 0
        normalized_keep = {
            (*key[:6], "" if not key[6] else format(Decimal(key[6]).normalize(), "f"))
            for key in keep_keys
        }
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT source, bookmaker, source_event_id, market, outcome, period, line
                   FROM quotes WHERE source = ?""",
                (source,),
            ).fetchall()
            for row in rows:
                key = (
                    row["source"], row["bookmaker"], row["source_event_id"], row["market"],
                    row["outcome"], row["period"], row["line"],
                )
                normalized_key = (*key[:6], "" if not key[6] else format(Decimal(key[6]).normalize(), "f"))
                if normalized_key not in normalized_keep:
                    connection.execute(
                        """DELETE FROM quotes WHERE source = ? AND bookmaker = ? AND source_event_id = ?
                           AND market = ? AND outcome = ? AND period = ? AND line = ?""",
                        key,
                    )
                    deleted += 1
        return deleted

    def source_quote_count(self, source: str) -> int:
        with self._connect() as connection:
            return connection.execute("SELECT COUNT(*) FROM quotes WHERE source = ?", (source,)).fetchone()[0]

    def record_source_success(self, source: str) -> int:
        count = self.source_quote_count(source)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO source_runs(source, status, finished_at, quote_count, error)
                VALUES (?, 'ok', ?, ?, NULL)
                ON CONFLICT(source) DO UPDATE SET
                    status = 'ok', finished_at = excluded.finished_at,
                    quote_count = excluded.quote_count, error = NULL
                """,
                (source, datetime.now(UTC).isoformat(), count),
            )
        return count

    def all_quotes(self) -> list[Quote]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM quotes").fetchall()
        return [
            Quote(
                source=row["source"],
                bookmaker=row["bookmaker"],
                source_event_id=row["source_event_id"],
                sport=row["sport"],
                league=row["league"],
                home_team=row["home_team"],
                away_team=row["away_team"],
                starts_at=datetime.fromisoformat(row["starts_at"]),
                market=row["market"],
                outcome=row["outcome"],
                odds=Decimal(row["odds"]),
                line=Decimal(row["line"]) if row["line"] else None,
                period=row["period"],
                collected_at=datetime.fromisoformat(row["collected_at"]),
                url=row["url"],
            )
            for row in rows
        ]

    def source_states(self) -> dict[str, dict]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM source_runs").fetchall()
        return {
            row["source"]: {
                "status": row["status"],
                "finished_at": row["finished_at"],
                "quote_count": row["quote_count"],
                "error": row["error"],
            }
            for row in rows
        }

    def bookmakers(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT bookmaker, COUNT(*) AS quote_count,
                       MAX(collected_at) AS last_quote_at,
                       GROUP_CONCAT(DISTINCT source) AS sources
                FROM quotes GROUP BY bookmaker ORDER BY bookmaker
                """
            ).fetchall()
        return [
            {
                "name": row["bookmaker"],
                "quote_count": row["quote_count"],
                "last_quote_at": row["last_quote_at"],
                "sources": row["sources"].split(","),
                "is_demo": row["sources"] == "demo",
            }
            for row in rows
        ]

    def quote_count(self) -> int:
        with self._connect() as connection:
            return connection.execute("SELECT COUNT(*) FROM quotes").fetchone()[0]

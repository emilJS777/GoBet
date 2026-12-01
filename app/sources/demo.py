from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from ..models import Quote, QuoteBatch


class DemoSource:
    name = "demo"
    is_demo = True

    async def fetch(self) -> list[Quote]:
        now = datetime.now(UTC)
        quotes: list[Quote] = []

        def add(
            bookmaker: str,
            event_id: str,
            sport: str,
            league: str,
            home: str,
            away: str,
            start: datetime,
            market: str,
            outcome: str,
            odds: str,
            line: str | None = None,
        ) -> None:
            quotes.append(
                Quote(
                    source=self.name,
                    bookmaker=bookmaker,
                    source_event_id=event_id,
                    sport=sport,
                    league=league,
                    home_team=home,
                    away_team=away,
                    starts_at=start,
                    market=market,
                    outcome=outcome,
                    odds=Decimal(odds),
                    line=Decimal(line) if line else None,
                    collected_at=now,
                )
            )

        start = now + timedelta(hours=5)
        rows = [
            ("DemoBook London", "Arsenal", "Chelsea", "home", "2.10"),
            ("DemoBook London", "Arsenal", "Chelsea", "draw", "3.40"),
            ("DemoBook London", "Arsenal", "Chelsea", "away", "4.10"),
            ("DemoBook Euro", "Arsenal FC", "Chelsea FC", "home", "2.00"),
            ("DemoBook Euro", "Arsenal FC", "Chelsea FC", "draw", "3.60"),
            ("DemoBook Euro", "Arsenal FC", "Chelsea FC", "away", "3.90"),
            ("DemoBook AM", "Arsenal", "Chelsea", "home", "2.08"),
            ("DemoBook AM", "Arsenal", "Chelsea", "draw", "3.50"),
            ("DemoBook AM", "Arsenal", "Chelsea", "away", "4.30"),
        ]
        for bookmaker, home, away, outcome, odds in rows:
            add(bookmaker, "demo-soccer-1", "soccer", "Demo Premier League", home, away, start, "moneyline_3way", outcome, odds)

        start = now + timedelta(hours=7)
        for bookmaker, home, away, outcome, odds in [
            ("DemoBook London", "Real Madrid CF", "FC Barcelona", "over", "2.10"),
            ("DemoBook London", "Real Madrid CF", "FC Barcelona", "under", "1.80"),
            ("DemoBook AM", "Real Madrid", "Barcelona", "over", "1.95"),
            ("DemoBook AM", "Real Madrid", "Barcelona", "under", "2.05"),
        ]:
            add(bookmaker, "demo-soccer-2", "soccer", "Demo La Liga", home, away, start, "totals", outcome, odds, "2.5")

        start = now + timedelta(hours=9)
        for bookmaker, outcome, odds in [
            ("DemoBook London", "home", "2.08"),
            ("DemoBook London", "away", "1.82"),
            ("DemoBook Euro", "home", "1.91"),
            ("DemoBook Euro", "away", "2.10"),
        ]:
            add(bookmaker, "demo-nba-1", "basketball", "Demo Basketball", "Lakers", "Celtics", start, "moneyline_2way", outcome, odds)

        # A non-arbitrage event demonstrates that the scanner filters negative edges.
        start = now + timedelta(hours=11)
        for bookmaker, outcome, odds in [
            ("DemoBook London", "home", "1.75"),
            ("DemoBook London", "away", "2.00"),
            ("DemoBook AM", "home", "1.80"),
            ("DemoBook AM", "away", "1.95"),
        ]:
            add(bookmaker, "demo-tennis-1", "tennis", "Demo Tennis", "Player A", "Player B", start, "moneyline_2way", outcome, odds)
        return quotes

    async def fetch_batches(self):
        quotes = await self.fetch()
        event_ids = dict.fromkeys(quote.source_event_id for quote in quotes)
        for event_id in event_ids:
            yield QuoteBatch(tuple(quote for quote in quotes if quote.source_event_id == event_id), replace_boards=True)

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

import httpx

from ..config import Settings
from ..models import Quote, QuoteBatch


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


class TheOddsApiSource:
    name = "odds-api"
    is_demo = False

    def __init__(self, settings: Settings):
        if not settings.odds_api_key:
            raise ValueError("ODDS_API_KEY is required")
        self.api_key = settings.odds_api_key
        self.sports = settings.odds_api_sports
        self.regions = settings.odds_api_regions
        self.markets = settings.odds_api_markets

    async def fetch(self) -> list[Quote]:
        quotes: list[Quote] = []
        async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
            for sport_key in self.sports:
                for event in await self._fetch_sport(client, sport_key):
                    quotes.extend(self._event_quotes(sport_key, event))
        return quotes

    async def fetch_batches(self):
        async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
            for sport_key in self.sports:
                events = await self._fetch_sport(client, sport_key)
                for event in events:
                    quotes = self._event_quotes(sport_key, event)
                    if quotes:
                        # Each event is available to the engine before later sports arrive.
                        yield QuoteBatch(tuple(quotes), replace_boards=True)

    async def _fetch_sport(self, client: httpx.AsyncClient, sport_key: str) -> list[dict]:
        """Fetch one sport without ever exposing the apiKey in public errors."""
        try:
            response = await client.get(
                f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds/",
                params={
                    "apiKey": self.api_key,
                    "regions": self.regions,
                    "markets": self.markets,
                    "oddsFormat": "decimal",
                    "dateFormat": "iso",
                },
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as error:
            raise RuntimeError(
                f"The Odds API returned HTTP {error.response.status_code} for {sport_key}"
            ) from None
        except httpx.RequestError as error:
            raise RuntimeError(
                f"The Odds API network error for {sport_key}: {type(error).__name__}"
            ) from None
        except ValueError:
            raise RuntimeError(f"The Odds API returned invalid JSON for {sport_key}") from None
        if not isinstance(payload, list):
            raise RuntimeError(f"The Odds API returned an unexpected payload for {sport_key}")
        return payload

    def _event_quotes(self, sport_key: str, event: dict) -> list[Quote]:
        result: list[Quote] = []
        home = event["home_team"]
        away = event["away_team"]
        for bookmaker in event.get("bookmakers", []):
            for market in bookmaker.get("markets", []):
                market_key = market.get("key")
                if market_key == "h2h":
                    normalized_market = "moneyline_3way" if sport_key.startswith("soccer") else "moneyline_2way"
                elif market_key == "totals":
                    normalized_market = "totals"
                else:
                    continue
                collected_at = _timestamp(market.get("last_update") or bookmaker["last_update"])
                for item in market.get("outcomes", []):
                    name = item.get("name", "")
                    if market_key == "h2h":
                        if name == home:
                            outcome = "home"
                        elif name == away:
                            outcome = "away"
                        elif name.casefold() == "draw":
                            outcome = "draw"
                        else:
                            continue
                    elif name.casefold() in {"over", "under"}:
                        outcome = name.casefold()
                    else:
                        continue
                    try:
                        odds = Decimal(str(item["price"]))
                        if odds <= 1:
                            continue
                        line = Decimal(str(item["point"])) if item.get("point") is not None else None
                        quote = Quote(
                            source=self.name,
                            bookmaker=bookmaker["title"],
                            source_event_id=event["id"],
                            sport=event.get("sport_key", sport_key),
                            league=event.get("sport_title", sport_key),
                            home_team=home,
                            away_team=away,
                            starts_at=_timestamp(event["commence_time"]),
                            market=normalized_market,
                            outcome=outcome,
                            odds=odds,
                            line=line,
                            collected_at=collected_at,
                        )
                    except (KeyError, InvalidOperation, ValueError):
                        continue
                    result.append(quote)
        return result

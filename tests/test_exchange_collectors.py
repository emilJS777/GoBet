import asyncio
import pytest
from datetime import UTC, datetime
from decimal import Decimal

from app.sources.betsson import BetssonSource, _price as betsson_price
from app.sources.matchbook import MatchbookSource
from app.sources.smarkets import SmarketsSource
from app.sources.shuffle import ShuffleSource
from app.config import Settings


def test_betsson_fractional_price_is_profit_plus_stake():
    assert betsson_price("9/2,22/5,9/2") == Decimal("5.4")
    assert betsson_price("39/100,19/50,39/100") == Decimal("1.38")
    assert betsson_price("14/25,57/100,14/25") == Decimal("1.57")


def test_betsson_event_parser_uses_external_reference_ids():
    source = BetssonSource(Settings())
    source._definitions = {
        "1": {"name": "1x2", "market_type": "Result", "variants": {}},
        "18": {"name": "Total", "market_type": "Total", "variants": {}},
    }
    event = {
        "idfoevent": "4324385.1",
        "participantname_home": "Real Sociedad",
        "participantname_away": "Real Madrid",
        "idfosporttype": "FBL",
        "tournamentname": "LaLiga - Espagne",
        "idfotournament": "20880",
        "tsstart": "2026-12-02T19:00:00.000+01:00",
        "markets": [{
            "idfobolifestate": "O",
            "externalreference": "1",
            "selections": [
                {"externalreference": "1", "latestprices": "9/2,22/5,9/2", "idfobolifestate": "N"},
                {"externalreference": "2", "latestprices": "39/10,79/20,77/20", "idfobolifestate": "N"},
                {"externalreference": "3", "latestprices": "39/100,19/50,39/100", "idfobolifestate": "N"},
            ],
        }, {
            "idfobolifestate": "O",
            "externalreference": "18/total=3.5",
            "line": "3.5",
            "selections": [
                {"externalreference": "12", "latestprices": "61/100,13/20,16/25", "idfobolifestate": "N", "line": "3.5"},
                {"externalreference": "13", "latestprices": "17/20,81/100,41/50", "idfobolifestate": "N", "line": "3.5"},
            ],
        }],
    }
    quotes = source.parse_event(event, datetime.now(UTC))
    assert len(quotes) == 5
    assert {quote.outcome: quote.odds for quote in quotes if quote.market == "moneyline_3way"} == {
        "home": Decimal("5.4"), "draw": Decimal("4.95"), "away": Decimal("1.38"),
    }
    assert all(quote.bookmaker == "Betsson" for quote in quotes)
    expected = "https://betsson.fr/fr/competitions/football/laliga-espagne/real-sociedad-vs-real-madrid?competition_id=20880&match_id=4324385.1"
    assert all(quote.url == expected for quote in quotes)


def test_matchbook_decimal_back_prices_and_outcomes():
    source = MatchbookSource(Settings())
    event = {
        "id": "evt-1",
        "name": "Arsenal vs Chelsea",
        "sport-id": 15,
        "start": "2027-01-01T18:00:00.000Z",
        "status": "open",
        "category-id": [15, 1],
        "markets": [{
            "name": "Match Odds", "status": "open",
            "runners": [
                {"name": "Arsenal", "status": "open", "prices": [{"side": "back", "decimal-odds": 2.1}]},
                {"name": "Draw", "status": "open", "prices": [{"side": "back", "decimal-odds": 3.4}]},
                {"name": "Chelsea", "status": "open", "prices": [{"side": "back", "decimal-odds": 4.0}]},
            ],
        }, {
            "name": "Total", "status": "open",
            "runners": [
                {"name": "OVER 2.5", "status": "open", "prices": [{"side": "back", "decimal-odds": 2.0}]},
                {"name": "UNDER 2.5", "status": "open", "prices": [{"side": "back", "decimal-odds": 1.9}]},
            ],
        }],
    }
    quotes = source.parse_event(event, datetime.now(UTC))
    assert len(quotes) == 5
    assert all(quote.bookmaker == "Matchbook Exchange" for quote in quotes)
    assert all(quote.url == "https://www.matchbook.com/events/evt-1" for quote in quotes)
    assert {quote.outcome for quote in quotes} == {"home", "draw", "away", "over", "under"}


def test_smarkets_bids_convert_to_decimal_back_odds():
    import httpx
    source = SmarketsSource(Settings())
    event = {
        "id": "45456966",
        "full_slug": "/sport/football/england-premier-league/2026/12/02/19-30/manchester-city-vs-leeds-united",
        "start_datetime": "2026-12-02T19:30:00.000Z",
    }
    market = {"id": "180312585", "market_type": {"name": "WINNER_3_WAY"}}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/contracts/"):
            return httpx.Response(200, json={"contracts": [
                {"id": "496716441", "contract_type": {"name": "HOME"}, "name": "Man City", "slug": "home"},
                {"id": "496716443", "contract_type": {"name": "DRAW"}, "name": "Draw", "slug": "draw"},
                {"id": "496716442", "contract_type": {"name": "AWAY"}, "name": "Leeds", "slug": "away"},
            ]})
        if request.url.path.endswith("/quotes/"):
            return httpx.Response(200, json={
                "496716441": {"bids": [{"price": 5917}]},
                "496716443": {"bids": [{"price": 1818}]},
                "496716442": {"bids": [{"price": 2174}]},
            })
        return httpx.Response(404)

    source.transport = httpx.MockTransport(handler)

    async def run():
        async with httpx.AsyncClient(transport=source.transport) as client:
            return await source._market_quotes(client, event, market, datetime.now(UTC))

    quotes = asyncio.run(run())
    assert len(quotes) == 3
    assert quotes[0].home_team == "Manchester City"
    assert quotes[0].away_team == "Leeds United"
    assert quotes[0].url == "https://smarkets.com" + event["full_slug"]
    odds = {quote.outcome: quote.odds for quote in quotes}
    assert odds["home"] == Decimal(10000) / Decimal(5917)
    assert odds["draw"] == Decimal(10000) / Decimal(1818)
    assert odds["away"] == Decimal(10000) / Decimal(2174)


def test_shuffle_graphql_fixture_parser():
    source = ShuffleSource(Settings())
    source._definitions = {
        "1": {"name": "1x2", "market_type": "Result", "variants": {}},
        "18": {"name": "Total", "market_type": "Total", "variants": {}},
    }
    fixture = {
        "id": "fixture-uuid",
        "slug": "72221444-arsenal-vs-chelsea",
        "startTime": "2027-01-01T18:00:00.000Z",
        "competitors": [
            {"displayName": "Arsenal", "isHome": True},
            {"displayName": "Chelsea", "isHome": False},
        ],
        "competition": {"name": "Premier League", "slug": "17-premier-league", "category": {"sports": "SOCCER", "slug": "1-england"}},
        "defaultMarketsInfo": {
            "defaultMarket": {
                "display": {"typeId": "1"},
                "odds": [{"status": "OPEN", "selections": [
                    {"status": "TRADING", "providerId": "sr:match:1/1/1", "oddsNumerator": "210", "oddsDenominator": "100"},
                    {"status": "TRADING", "providerId": "sr:match:1/1/2", "oddsNumerator": "340", "oddsDenominator": "100"},
                    {"status": "TRADING", "providerId": "sr:match:1/1/3", "oddsNumerator": "400", "oddsDenominator": "100"},
                ]}],
            },
            "threewayDefaultMarkets": [],
        },
    }
    quotes = source.parse_fixture(fixture, datetime.now(UTC))
    assert len(quotes) == 3
    assert quotes[0].bookmaker == "Shuffle"
    assert quotes[0].home_team == "Arsenal"
    assert quotes[0].away_team == "Chelsea"
    assert quotes[0].odds == Decimal("2.1")
    assert quotes[0].url == "https://shuffle.com/sports/soccer/1-england/17-premier-league/72221444-arsenal-vs-chelsea"


def test_smarkets_retry_after_is_preserved():
    import httpx
    from app.sources.errors import RetryAfterError
    source = SmarketsSource(Settings())

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "7"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await source._get(client, "https://api.smarkets.com/v3/events/")

    with pytest.raises(RetryAfterError) as captured:
        asyncio.run(run())
    assert captured.value.retry_after == 7

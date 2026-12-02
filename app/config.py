from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


@dataclass(frozen=True, slots=True)
class Settings:
    database_path: str = "data/gobet.db"
    demo_autoload: bool = True
    max_quote_age_seconds: int = 300
    odds_api_key: str | None = None
    odds_api_sports: tuple[str, ...] = ("soccer_epl", "basketball_nba")
    odds_api_regions: str = "eu,uk"
    odds_api_markets: str = "h2h,totals"
    ingest_token: str | None = None
    refresh_interval_seconds: int = 0
    odds_api_io_key: str | None = None
    odds_api_io_sports: tuple[str, ...] = ("football", "basketball", "tennis")
    odds_api_io_bookmakers: tuple[str, ...] = ()
    odds_api_io_markets: tuple[str, ...] = (
        "ML", "Spread", "Totals", "Both Teams To Score", "Double Chance",
        "Draw No Bet", "European Handicap", "Half Time / Full Time", "Odd/Even",
        "First Team To Score", "Last Team To Score", "Team Total Home", "Team Total Away",
    )
    odds_api_io_max_events: int = 100
    odds_api_io_status: str = "prematch"
    odds_api_io_stream_enabled: bool = True
    armenia_bookmakers: tuple[str, ...] = ()
    cloudbet_api_key: str | None = None
    cloudbet_sports: tuple[str, ...] = ("soccer", "basketball", "tennis")
    cloudbet_max_competitions: int = 20
    cloudbet_poll_interval_seconds: int = 60
    cloudbet_stream_enabled: bool = True
    stake_api_key: str | None = None
    stake_sports: tuple[str, ...] = ("soccer", "basketball", "tennis")
    stake_max_tournaments: int = 20
    stake_poll_interval_seconds: int = 15
    stake_stream_enabled: bool = True
    autonomous_collection_enabled: bool = False
    collection_sources: tuple[str, ...] = ()
    collection_max_parallel: int = 4
    collection_source_parallelism: int = 4
    direct_collectors_json: str = "[]"
    cloudbet_public_enabled: bool = False
    cloudbet_public_competitions: tuple[str, ...] = (
        "soccer-england-premier-league", "soccer-spain-laliga", "soccer-france-ligue-1",
    )
    cloudbet_public_max_events: int = 50
    cloudbet_public_poll_interval_seconds: int = 15
    cloudbet_public_stream_enabled: bool = True
    roobet_enabled: bool = False
    roobet_brand_id: str = "2186449803775455232"
    roobet_feed_id: str = "3592261239572"
    roobet_max_events: int = 100
    roobet_poll_interval_seconds: int = 15
    roobet_stream_enabled: bool = True
    smarkets_enabled: bool = False
    smarkets_league_ids: tuple[str, ...] = ("25508311",)
    smarkets_max_events: int = 20
    smarkets_max_markets_per_event: int = 20
    smarkets_poll_interval_seconds: int = 15
    smarkets_stream_enabled: bool = True
    matchbook_enabled: bool = False
    matchbook_sport_ids: tuple[str, ...] = ("15",)
    matchbook_max_events: int = 100
    matchbook_poll_interval_seconds: int = 15
    matchbook_stream_enabled: bool = True
    bcgame_enabled: bool = False
    bcgame_brand_id: str = "2103509236163162112"
    bcgame_feed_id: str = "3592266369662"
    bcgame_max_events: int = 100
    bcgame_poll_interval_seconds: int = 15
    bcgame_stream_enabled: bool = True
    betsson_enabled: bool = False
    betsson_market_group_ids: tuple[str, ...] = ("90162.1",)
    betsson_max_events: int = 20
    betsson_poll_interval_seconds: int = 15
    betsson_stream_enabled: bool = True
    shuffle_enabled: bool = False
    shuffle_max_events: int = 9
    shuffle_poll_interval_seconds: int = 15
    shuffle_stream_enabled: bool = True
    vave_enabled: bool = False
    vave_max_events: int = 10
    vave_poll_interval_seconds: int = 30
    vave_stream_enabled: bool = True
    ivibet_enabled: bool = False
    ivibet_max_events: int = 10
    ivibet_poll_interval_seconds: int = 30
    ivibet_stream_enabled: bool = True
    national_casino_enabled: bool = False
    national_casino_max_events: int = 10
    national_casino_poll_interval_seconds: int = 30
    national_casino_stream_enabled: bool = True
    bizzo_enabled: bool = False
    bizzo_max_events: int = 10
    bizzo_poll_interval_seconds: int = 30
    bizzo_stream_enabled: bool = True
    hellspin_enabled: bool = False
    hellspin_max_events: int = 10
    hellspin_poll_interval_seconds: int = 30
    hellspin_stream_enabled: bool = True
    slotsgem_enabled: bool = False
    slotsgem_max_events: int = 10
    slotsgem_poll_interval_seconds: int = 30
    slotsgem_stream_enabled: bool = True
    dragonslots_enabled: bool = False
    dragonslots_max_events: int = 10
    dragonslots_poll_interval_seconds: int = 30
    dragonslots_stream_enabled: bool = True
    duelbits_enabled: bool = False
    duelbits_max_events: int = 10
    duelbits_poll_interval_seconds: int = 30
    duelbits_stream_enabled: bool = True
    betclic_enabled: bool = False
    betclic_max_events: int = 20
    betclic_poll_interval_seconds: int = 30
    betclic_stream_enabled: bool = True
    spreadex_enabled: bool = False
    spreadex_max_events: int = 24
    spreadex_poll_interval_seconds: int = 30
    spreadex_stream_enabled: bool = True
    polymarket_enabled: bool = False
    polymarket_max_events: int = 20
    polymarket_poll_interval_seconds: int = 30
    polymarket_stream_enabled: bool = True
    winamax_enabled: bool = False
    winamax_max_events: int = 20
    winamax_poll_interval_seconds: int = 30
    winamax_stream_enabled: bool = True
    sx_bet_enabled: bool = False
    sx_bet_max_events: int = 20
    sx_bet_poll_interval_seconds: int = 30
    sx_bet_stream_enabled: bool = True
    maxbet_enabled: bool = False
    maxbet_max_events: int = 20
    maxbet_poll_interval_seconds: int = 30
    maxbet_stream_enabled: bool = True
    twenty_bet_enabled: bool = False
    twenty_bet_max_events: int = 10
    twenty_bet_poll_interval_seconds: int = 30
    twenty_bet_stream_enabled: bool = True
    unibet_enabled: bool = False
    unibet_max_events: int = 10
    unibet_poll_interval_seconds: int = 60
    unibet_stream_enabled: bool = True
    pmu_enabled: bool = False
    pmu_max_events: int = 20
    pmu_poll_interval_seconds: int = 30
    pmu_stream_enabled: bool = True
    vbet_enabled: bool = False
    vbet_max_events: int = 20
    vbet_poll_interval_seconds: int = 30
    vbet_stream_enabled: bool = True
    genybet_enabled: bool = False
    genybet_max_events: int = 20
    genybet_poll_interval_seconds: int = 30
    genybet_stream_enabled: bool = True
    daznbet_enabled: bool = False
    daznbet_max_events: int = 20
    daznbet_poll_interval_seconds: int = 30
    daznbet_stream_enabled: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        return cls(
            database_path=os.getenv("DATABASE_PATH", "data/gobet.db"),
            demo_autoload=_as_bool(os.getenv("DEMO_AUTOLOAD"), True),
            max_quote_age_seconds=int(os.getenv("MAX_QUOTE_AGE_SECONDS", "300")),
            odds_api_key=os.getenv("ODDS_API_KEY") or None,
            odds_api_sports=_csv(os.getenv("ODDS_API_SPORTS", "soccer_epl,basketball_nba")),
            odds_api_regions=os.getenv("ODDS_API_REGIONS", "eu,uk"),
            odds_api_markets=os.getenv("ODDS_API_MARKETS", "h2h,totals"),
            ingest_token=os.getenv("INGEST_TOKEN") or None,
            refresh_interval_seconds=int(os.getenv("REFRESH_INTERVAL_SECONDS", "0")),
            odds_api_io_key=os.getenv("ODDS_API_IO_KEY") or None,
            odds_api_io_sports=_csv(os.getenv("ODDS_API_IO_SPORTS", "football,basketball,tennis")),
            odds_api_io_bookmakers=_csv(os.getenv("ODDS_API_IO_BOOKMAKERS", "")),
            odds_api_io_markets=_csv(os.getenv(
                "ODDS_API_IO_MARKETS",
                "ML,Spread,Totals,Both Teams To Score,Double Chance,Draw No Bet,European Handicap,Half Time / Full Time,Odd/Even,First Team To Score,Last Team To Score,Team Total Home,Team Total Away",
            )),
            odds_api_io_max_events=int(os.getenv("ODDS_API_IO_MAX_EVENTS", "100")),
            odds_api_io_status=os.getenv("ODDS_API_IO_STATUS", "prematch"),
            odds_api_io_stream_enabled=_as_bool(os.getenv("ODDS_API_IO_STREAM_ENABLED"), True),
            armenia_bookmakers=_csv(os.getenv("ARMENIA_BOOKMAKERS", "")),
            cloudbet_api_key=os.getenv("CLOUDBET_API_KEY") or None,
            cloudbet_sports=_csv(os.getenv("CLOUDBET_SPORTS", "soccer,basketball,tennis")),
            cloudbet_max_competitions=int(os.getenv("CLOUDBET_MAX_COMPETITIONS", "20")),
            cloudbet_poll_interval_seconds=int(os.getenv("CLOUDBET_POLL_INTERVAL_SECONDS", "60")),
            cloudbet_stream_enabled=_as_bool(os.getenv("CLOUDBET_STREAM_ENABLED"), True),
            stake_api_key=os.getenv("STAKE_API_KEY") or None,
            stake_sports=_csv(os.getenv("STAKE_SPORTS", "soccer,basketball,tennis")),
            stake_max_tournaments=int(os.getenv("STAKE_MAX_TOURNAMENTS", "20")),
            stake_poll_interval_seconds=int(os.getenv("STAKE_POLL_INTERVAL_SECONDS", "15")),
            stake_stream_enabled=_as_bool(os.getenv("STAKE_STREAM_ENABLED"), True),
            autonomous_collection_enabled=_as_bool(os.getenv("AUTONOMOUS_COLLECTION_ENABLED"), False),
            collection_sources=_csv(os.getenv("COLLECTION_SOURCES", "")),
            collection_max_parallel=int(os.getenv("COLLECTION_MAX_PARALLEL", "4")),
            collection_source_parallelism=int(os.getenv("COLLECTION_SOURCE_PARALLELISM", "4")),
            direct_collectors_json=os.getenv("DIRECT_COLLECTORS_JSON", "[]"),
            cloudbet_public_enabled=_as_bool(os.getenv("CLOUDBET_PUBLIC_ENABLED"), False),
            cloudbet_public_competitions=_csv(os.getenv("CLOUDBET_PUBLIC_COMPETITIONS", "soccer-england-premier-league,soccer-spain-laliga,soccer-france-ligue-1")),
            cloudbet_public_max_events=int(os.getenv("CLOUDBET_PUBLIC_MAX_EVENTS", "50")),
            cloudbet_public_poll_interval_seconds=int(os.getenv("CLOUDBET_PUBLIC_POLL_INTERVAL_SECONDS", "15")),
            cloudbet_public_stream_enabled=_as_bool(os.getenv("CLOUDBET_PUBLIC_STREAM_ENABLED"), True),
            roobet_enabled=_as_bool(os.getenv("ROOBET_ENABLED"), False),
            roobet_brand_id=os.getenv("ROOBET_BRAND_ID", "2186449803775455232"),
            roobet_feed_id=os.getenv("ROOBET_FEED_ID", "3592261239572"),
            roobet_max_events=int(os.getenv("ROOBET_MAX_EVENTS", "100")),
            roobet_poll_interval_seconds=int(os.getenv("ROOBET_POLL_INTERVAL_SECONDS", "15")),
            roobet_stream_enabled=_as_bool(os.getenv("ROOBET_STREAM_ENABLED"), True),
            smarkets_enabled=_as_bool(os.getenv("SMARKETS_ENABLED"), False),
            smarkets_league_ids=_csv(os.getenv("SMARKETS_LEAGUE_IDS", "25508311")),
            smarkets_max_events=int(os.getenv("SMARKETS_MAX_EVENTS", "20")),
            smarkets_max_markets_per_event=int(os.getenv("SMARKETS_MAX_MARKETS_PER_EVENT", "20")),
            smarkets_poll_interval_seconds=int(os.getenv("SMARKETS_POLL_INTERVAL_SECONDS", "15")),
            smarkets_stream_enabled=_as_bool(os.getenv("SMARKETS_STREAM_ENABLED"), True),
            matchbook_enabled=_as_bool(os.getenv("MATCHBOOK_ENABLED"), False),
            matchbook_sport_ids=_csv(os.getenv("MATCHBOOK_SPORT_IDS", "15")),
            matchbook_max_events=int(os.getenv("MATCHBOOK_MAX_EVENTS", "100")),
            matchbook_poll_interval_seconds=int(os.getenv("MATCHBOOK_POLL_INTERVAL_SECONDS", "15")),
            matchbook_stream_enabled=_as_bool(os.getenv("MATCHBOOK_STREAM_ENABLED"), True),
            bcgame_enabled=_as_bool(os.getenv("BCGAME_ENABLED"), False),
            bcgame_brand_id=os.getenv("BCGAME_BRAND_ID", "2103509236163162112"),
            bcgame_feed_id=os.getenv("BCGAME_FEED_ID", "3592266369662"),
            bcgame_max_events=int(os.getenv("BCGAME_MAX_EVENTS", "100")),
            bcgame_poll_interval_seconds=int(os.getenv("BCGAME_POLL_INTERVAL_SECONDS", "15")),
            bcgame_stream_enabled=_as_bool(os.getenv("BCGAME_STREAM_ENABLED"), True),
            betsson_enabled=_as_bool(os.getenv("BETSSON_ENABLED"), False),
            betsson_market_group_ids=_csv(os.getenv("BETSSON_MARKET_GROUP_IDS", "90162.1")),
            betsson_max_events=int(os.getenv("BETSSON_MAX_EVENTS", "20")),
            betsson_poll_interval_seconds=int(os.getenv("BETSSON_POLL_INTERVAL_SECONDS", "15")),
            betsson_stream_enabled=_as_bool(os.getenv("BETSSON_STREAM_ENABLED"), True),
            shuffle_enabled=_as_bool(os.getenv("SHUFFLE_ENABLED"), False),
            shuffle_max_events=int(os.getenv("SHUFFLE_MAX_EVENTS", "9")),
            shuffle_poll_interval_seconds=int(os.getenv("SHUFFLE_POLL_INTERVAL_SECONDS", "15")),
            shuffle_stream_enabled=_as_bool(os.getenv("SHUFFLE_STREAM_ENABLED"), True),
            vave_enabled=_as_bool(os.getenv("VAVE_ENABLED"), False),
            vave_max_events=int(os.getenv("VAVE_MAX_EVENTS", "10")),
            vave_poll_interval_seconds=int(os.getenv("VAVE_POLL_INTERVAL_SECONDS", "30")),
            vave_stream_enabled=_as_bool(os.getenv("VAVE_STREAM_ENABLED"), True),
            ivibet_enabled=_as_bool(os.getenv("IVIBET_ENABLED"), False),
            ivibet_max_events=int(os.getenv("IVIBET_MAX_EVENTS", "10")),
            ivibet_poll_interval_seconds=int(os.getenv("IVIBET_POLL_INTERVAL_SECONDS", "30")),
            ivibet_stream_enabled=_as_bool(os.getenv("IVIBET_STREAM_ENABLED"), True),
            national_casino_enabled=_as_bool(os.getenv("NATIONAL_CASINO_ENABLED"), False),
            national_casino_max_events=int(os.getenv("NATIONAL_CASINO_MAX_EVENTS", "10")),
            national_casino_poll_interval_seconds=int(os.getenv("NATIONAL_CASINO_POLL_INTERVAL_SECONDS", "30")),
            national_casino_stream_enabled=_as_bool(os.getenv("NATIONAL_CASINO_STREAM_ENABLED"), True),
            bizzo_enabled=_as_bool(os.getenv("BIZZO_ENABLED"), False),
            bizzo_max_events=int(os.getenv("BIZZO_MAX_EVENTS", "10")),
            bizzo_poll_interval_seconds=int(os.getenv("BIZZO_POLL_INTERVAL_SECONDS", "30")),
            bizzo_stream_enabled=_as_bool(os.getenv("BIZZO_STREAM_ENABLED"), True),
            hellspin_enabled=_as_bool(os.getenv("HELLSPIN_ENABLED"), False),
            hellspin_max_events=int(os.getenv("HELLSPIN_MAX_EVENTS", "10")),
            hellspin_poll_interval_seconds=int(os.getenv("HELLSPIN_POLL_INTERVAL_SECONDS", "30")),
            hellspin_stream_enabled=_as_bool(os.getenv("HELLSPIN_STREAM_ENABLED"), True),
            slotsgem_enabled=_as_bool(os.getenv("SLOTSGEM_ENABLED"), False),
            slotsgem_max_events=int(os.getenv("SLOTSGEM_MAX_EVENTS", "10")),
            slotsgem_poll_interval_seconds=int(os.getenv("SLOTSGEM_POLL_INTERVAL_SECONDS", "30")),
            slotsgem_stream_enabled=_as_bool(os.getenv("SLOTSGEM_STREAM_ENABLED"), True),
            dragonslots_enabled=_as_bool(os.getenv("DRAGONSLOTS_ENABLED"), False),
            dragonslots_max_events=int(os.getenv("DRAGONSLOTS_MAX_EVENTS", "10")),
            dragonslots_poll_interval_seconds=int(os.getenv("DRAGONSLOTS_POLL_INTERVAL_SECONDS", "30")),
            dragonslots_stream_enabled=_as_bool(os.getenv("DRAGONSLOTS_STREAM_ENABLED"), True),
            duelbits_enabled=_as_bool(os.getenv("DUELBITS_ENABLED"), False),
            duelbits_max_events=int(os.getenv("DUELBITS_MAX_EVENTS", "10")),
            duelbits_poll_interval_seconds=int(os.getenv("DUELBITS_POLL_INTERVAL_SECONDS", "30")),
            duelbits_stream_enabled=_as_bool(os.getenv("DUELBITS_STREAM_ENABLED"), True),
            betclic_enabled=_as_bool(os.getenv("BETCLIC_ENABLED"), False),
            betclic_max_events=int(os.getenv("BETCLIC_MAX_EVENTS", "20")),
            betclic_poll_interval_seconds=int(os.getenv("BETCLIC_POLL_INTERVAL_SECONDS", "30")),
            betclic_stream_enabled=_as_bool(os.getenv("BETCLIC_STREAM_ENABLED"), True),
            spreadex_enabled=_as_bool(os.getenv("SPREADEX_ENABLED"), False),
            spreadex_max_events=int(os.getenv("SPREADEX_MAX_EVENTS", "24")),
            spreadex_poll_interval_seconds=int(os.getenv("SPREADEX_POLL_INTERVAL_SECONDS", "30")),
            spreadex_stream_enabled=_as_bool(os.getenv("SPREADEX_STREAM_ENABLED"), True),
            polymarket_enabled=_as_bool(os.getenv("POLYMARKET_ENABLED"), False),
            polymarket_max_events=int(os.getenv("POLYMARKET_MAX_EVENTS", "20")),
            polymarket_poll_interval_seconds=int(os.getenv("POLYMARKET_POLL_INTERVAL_SECONDS", "30")),
            polymarket_stream_enabled=_as_bool(os.getenv("POLYMARKET_STREAM_ENABLED"), True),
            winamax_enabled=_as_bool(os.getenv("WINAMAX_ENABLED"), False),
            winamax_max_events=int(os.getenv("WINAMAX_MAX_EVENTS", "20")),
            winamax_poll_interval_seconds=int(os.getenv("WINAMAX_POLL_INTERVAL_SECONDS", "30")),
            winamax_stream_enabled=_as_bool(os.getenv("WINAMAX_STREAM_ENABLED"), True),
            sx_bet_enabled=_as_bool(os.getenv("SX_BET_ENABLED"), False),
            sx_bet_max_events=int(os.getenv("SX_BET_MAX_EVENTS", "20")),
            sx_bet_poll_interval_seconds=int(os.getenv("SX_BET_POLL_INTERVAL_SECONDS", "30")),
            sx_bet_stream_enabled=_as_bool(os.getenv("SX_BET_STREAM_ENABLED"), True),
            maxbet_enabled=_as_bool(os.getenv("MAXBET_ENABLED"), False),
            maxbet_max_events=int(os.getenv("MAXBET_MAX_EVENTS", "20")),
            maxbet_poll_interval_seconds=int(os.getenv("MAXBET_POLL_INTERVAL_SECONDS", "30")),
            maxbet_stream_enabled=_as_bool(os.getenv("MAXBET_STREAM_ENABLED"), True),
            twenty_bet_enabled=_as_bool(os.getenv("TWENTY_BET_ENABLED"), False),
            twenty_bet_max_events=int(os.getenv("TWENTY_BET_MAX_EVENTS", "10")),
            twenty_bet_poll_interval_seconds=int(os.getenv("TWENTY_BET_POLL_INTERVAL_SECONDS", "30")),
            twenty_bet_stream_enabled=_as_bool(os.getenv("TWENTY_BET_STREAM_ENABLED"), True),
            unibet_enabled=_as_bool(os.getenv("UNIBET_ENABLED"), False),
            unibet_max_events=int(os.getenv("UNIBET_MAX_EVENTS", "10")),
            unibet_poll_interval_seconds=int(os.getenv("UNIBET_POLL_INTERVAL_SECONDS", "60")),
            unibet_stream_enabled=_as_bool(os.getenv("UNIBET_STREAM_ENABLED"), True),
            pmu_enabled=_as_bool(os.getenv("PMU_ENABLED"), False),
            pmu_max_events=int(os.getenv("PMU_MAX_EVENTS", "20")),
            pmu_poll_interval_seconds=int(os.getenv("PMU_POLL_INTERVAL_SECONDS", "30")),
            pmu_stream_enabled=_as_bool(os.getenv("PMU_STREAM_ENABLED"), True),
            vbet_enabled=_as_bool(os.getenv("VBET_ENABLED"), False),
            vbet_max_events=int(os.getenv("VBET_MAX_EVENTS", "20")),
            vbet_poll_interval_seconds=int(os.getenv("VBET_POLL_INTERVAL_SECONDS", "30")),
            vbet_stream_enabled=_as_bool(os.getenv("VBET_STREAM_ENABLED"), True),
            genybet_enabled=_as_bool(os.getenv("GENYBET_ENABLED"), False),
            genybet_max_events=int(os.getenv("GENYBET_MAX_EVENTS", "20")),
            genybet_poll_interval_seconds=int(os.getenv("GENYBET_POLL_INTERVAL_SECONDS", "30")),
            genybet_stream_enabled=_as_bool(os.getenv("GENYBET_STREAM_ENABLED"), True),
            daznbet_enabled=_as_bool(os.getenv("DAZNBET_ENABLED"), False),
            daznbet_max_events=int(os.getenv("DAZNBET_MAX_EVENTS", "20")),
            daznbet_poll_interval_seconds=int(os.getenv("DAZNBET_POLL_INTERVAL_SECONDS", "30")),
            daznbet_stream_enabled=_as_bool(os.getenv("DAZNBET_STREAM_ENABLED"), True),
        )

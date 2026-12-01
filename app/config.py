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
        )

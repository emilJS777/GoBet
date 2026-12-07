from __future__ import annotations

import asyncio
import hmac
import sqlite3
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from fastapi import Body, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .arbitrage import REQUIRED_OUTCOMES
from .catalog import OddsApiIoBookmakerCatalog
from .config import Settings
from .markets import line_required, outcomes_for_market
from .models import Opportunity, Quote, quote_key
from .normalization import normalize_outcome
from .picks import DEFAULT_MAX_OVERROUND, pick_express
from .repository import QuoteRepository
from .service import ScannerService
from .sources.cloudbet import CloudbetSource
from .sources.bcgame import BCGameSource
from .sources.betsson import BetssonSource
from .sources.cloudbet_public import CloudbetPublicSource
from .sources.betclic import BetclicSource
from .sources.duelbits import DuelbitsSource
from .sources.spreadex import SpreadexSource, SportingIndexSource
from .sources.polymarket import PolymarketSource
from .sources.winamax import WinamaxSource
from .sources.sxbet import SXBetSource
from .sources.maxbet import MaxbetSource
from .sources.unibet import UnibetSource
from .sources.pmu import PMUSource, PafSource
from .sources.daznbet import DAZNBetSource, VbetSource
from .sources.bwin import BwinSource
from .sources.ladbrokes import LadbrokesSource
from .sources.divvy import DivvySource
from .sources.betopenly import BetOpenlySource
from .sources.futuur import FutuurSource
from .sources.predict import PredictSource
from .sources.wamp import BetGoodwinSource, BetcenterSource
from .sources.genybet import GenybetSource
from .sources.demo import DemoSource
from .sources.odds_api import TheOddsApiSource
from .sources.generic_json import load_generic_sources
from .sources.matchbook import MatchbookSource
from .sources.odds_api_io import OddsApiIoSource
from .sources.roobet import RoobetSource
from .sources.smarkets import SmarketsSource
from .sources.shuffle import ShuffleSource
from .sources.vave import (
    BizzoSource, DragonSlotsSource, HellSpinSource, IvibetSource,
    NationalCasinoSource, SlotsGemSource, TwentyBetSource, VaveSource,
)
from .sources.stake import StakeSource

BASE_DIR = Path(__file__).resolve().parent


class QuoteInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    bookmaker: str = Field(min_length=1, max_length=120)
    source_event_id: str = Field(min_length=1, max_length=200)
    sport: str = Field(min_length=1, max_length=100)
    league: str = Field(min_length=1, max_length=160)
    home_team: str = Field(min_length=1, max_length=160)
    away_team: str = Field(min_length=1, max_length=160)
    starts_at: datetime
    market: str = Field(min_length=1, max_length=100)
    outcome: str = Field(min_length=1, max_length=60)
    odds: Decimal = Field(gt=1, le=100000)
    line: Decimal | None = None
    period: str = Field(default="full_time", min_length=1, max_length=50)
    collected_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    url: str | None = Field(default=None, max_length=1000)

    @field_validator("starts_at", "collected_at")
    @classmethod
    def aware_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("timestamp must include a timezone")
        return value

    @model_validator(mode="after")
    def validate_market(self) -> "QuoteInput":
        self.outcome = normalize_outcome(self.outcome)
        required = outcomes_for_market(self.market)
        if not required:
            raise ValueError(f"market {self.market!r} has no verified settlement model")
        if self.outcome not in required:
            raise ValueError(f"outcome {self.outcome!r} is invalid for {self.market}")
        if line_required(self.market) and self.line is None:
            raise ValueError("line is required for this market")
        if self.market == "european_handicap" and self.line is not None and self.line != self.line.to_integral_value():
            raise ValueError("european_handicap requires an integer line")
        return self

    def to_quote(self, source: str) -> Quote:
        return Quote(source=source, **self.model_dump())


def serialize_opportunity(item: Opportunity, now: datetime) -> dict:
    return {
        "id": item.id,
        "event": {
            "key": item.event_key,
            "sport": item.sport,
            "league": item.league,
            "home_team": item.home_team,
            "away_team": item.away_team,
            "starts_at": item.starts_at.isoformat(),
        },
        "market": item.market,
        "period": item.period,
        "line": None if item.line is None else float(item.line),
        "inverse_sum": float(item.inverse_sum),
        "overround_percent": float(item.inverse_sum * 100),
        "roi_percent": float(item.roi_percent),
        "bank": float(item.bank),
        "theoretical_profit": float(item.theoretical_profit),
        "minimum_return": float(item.minimum_return),
        "profit_after_rounding": float(item.profit_after_rounding),
        "maximum_return": float(item.maximum_return),
        "max_theoretical_profit": float(item.max_theoretical_profit),
        "risk_free_after_rounding": item.risk_free_after_rounding,
        "settlement": item.settlement,
        "scenario_returns": [
            {"name": scenario.name, "return_amount": float(scenario.return_amount), "profit": float(scenario.profit)}
            for scenario in item.scenario_returns
        ],
        "guaranteed_after_rounding": item.guaranteed_after_rounding,
        "is_stale": item.is_stale,
        "is_demo": all(stake.quote.source == "demo" for stake in item.stakes),
        "found_at": item.found_at.isoformat(),
        "legs": [
            {
                "bookmaker": stake.quote.bookmaker,
                "source": stake.quote.source,
                "is_demo": stake.quote.source == "demo",
                "outcome": stake.quote.outcome,
                "odds": float(stake.quote.odds),
                "stake": float(stake.amount),
                "payout": float(stake.payout),
                "collected_at": stake.quote.collected_at.isoformat(),
                "age_seconds": max(0, int((now - stake.quote.collected_at).total_seconds())),
                "url": stake.quote.url,
            }
            for stake in item.stakes
        ],
    }


def serialize_quote(quote: Quote) -> dict:
    return {
        "source": quote.source,
        "bookmaker": quote.bookmaker,
        "source_event_id": quote.source_event_id,
        "sport": quote.sport,
        "league": quote.league,
        "home_team": quote.home_team,
        "away_team": quote.away_team,
        "starts_at": quote.starts_at.isoformat(),
        "market": quote.market,
        "outcome": quote.outcome,
        "odds": float(quote.odds),
        "line": None if quote.line is None else float(quote.line),
        "period": quote.period,
        "collected_at": quote.collected_at.isoformat(),
        "is_demo": quote.source == "demo",
        "url": quote.url,
    }


def create_app(settings: Settings | None = None, catalog=None) -> FastAPI:
    settings = settings or Settings.from_env()
    repository = QuoteRepository(settings.database_path)

    def selected(name: str) -> bool:
        return not settings.collection_sources or name in settings.collection_sources

    sources = [DemoSource()] if settings.demo_autoload else []
    if not settings.demo_autoload:
        repository.delete_source("demo")
    if settings.odds_api_key:
        sources.append(TheOddsApiSource(settings))
    if settings.odds_api_io_key and selected("odds-api-io"):
        source = OddsApiIoSource(settings)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.odds_api_io_stream_enabled
        sources.append(source)
    if settings.cloudbet_api_key and selected("cloudbet"):
        source = CloudbetSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.cloudbet_stream_enabled
        sources.append(source)
    if settings.cloudbet_public_enabled and selected("cloudbet-public"):
        source = CloudbetPublicSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.cloudbet_public_stream_enabled
        sources.append(source)
    if settings.roobet_enabled and selected("roobet"):
        source = RoobetSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.roobet_stream_enabled
        sources.append(source)
    if settings.bcgame_enabled and selected("bc-game"):
        source = BCGameSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.bcgame_stream_enabled
        sources.append(source)
    if settings.smarkets_enabled and selected("smarkets"):
        source = SmarketsSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.smarkets_stream_enabled
        sources.append(source)
    if settings.matchbook_enabled and selected("matchbook"):
        source = MatchbookSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.matchbook_stream_enabled
        sources.append(source)
    if settings.betsson_enabled and selected("betsson"):
        source = BetssonSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.betsson_stream_enabled
        sources.append(source)
    if settings.shuffle_enabled and selected("shuffle"):
        source = ShuffleSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.shuffle_stream_enabled
        sources.append(source)
    if settings.duelbits_enabled and selected("duelbits"):
        source = DuelbitsSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.duelbits_stream_enabled
        sources.append(source)
    if settings.betclic_enabled and selected("betclic"):
        source = BetclicSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.betclic_stream_enabled
        sources.append(source)
    if settings.spreadex_enabled and selected("spreadex"):
        source = SpreadexSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.spreadex_stream_enabled
        sources.append(source)
    independent_collectors = (
        (settings.polymarket_enabled, "polymarket", PolymarketSource, settings.polymarket_stream_enabled),
        (settings.winamax_enabled, "winamax", WinamaxSource, settings.winamax_stream_enabled),
        (settings.sx_bet_enabled, "sx-bet", SXBetSource, settings.sx_bet_stream_enabled),
        (settings.maxbet_enabled, "maxbet", MaxbetSource, settings.maxbet_stream_enabled),
        (settings.unibet_enabled, "unibet", UnibetSource, settings.unibet_stream_enabled),
        (settings.pmu_enabled, "pmu", PMUSource, settings.pmu_stream_enabled),
        (settings.vbet_enabled, "vbet", VbetSource, settings.vbet_stream_enabled),
        (settings.genybet_enabled, "genybet", GenybetSource, settings.genybet_stream_enabled),
        (settings.daznbet_enabled, "daznbet", DAZNBetSource, settings.daznbet_stream_enabled),
        (settings.bwin_enabled, "bwin", BwinSource, settings.bwin_stream_enabled),
        (settings.paf_enabled, "paf", PafSource, settings.paf_stream_enabled),
        (settings.sporting_index_enabled, "sporting-index", SportingIndexSource, settings.sporting_index_stream_enabled),
        (settings.betgoodwin_enabled, "betgoodwin", BetGoodwinSource, settings.betgoodwin_stream_enabled),
        (settings.betcenter_enabled, "betcenter", BetcenterSource, settings.betcenter_stream_enabled),
        (settings.predict_enabled, "predict", PredictSource, settings.predict_stream_enabled),
        (settings.futuur_enabled, "futuur", FutuurSource, settings.futuur_stream_enabled),
        (settings.divvy_enabled, "divvy", DivvySource, settings.divvy_stream_enabled),
        (settings.ladbrokes_enabled, "ladbrokes", LadbrokesSource, settings.ladbrokes_stream_enabled),
        (settings.betopenly_enabled, "betopenly", BetOpenlySource, settings.betopenly_stream_enabled),
    )
    for enabled, name, collector, stream_enabled in independent_collectors:
        if enabled and selected(name):
            source = collector(settings, raw_repository=repository)
            source.stream_autostart = settings.autonomous_collection_enabled and stream_enabled
            sources.append(source)
    platform_collectors = (
        (settings.twenty_bet_enabled, "20bet", TwentyBetSource, settings.twenty_bet_stream_enabled),
        (settings.vave_enabled, "vave", VaveSource, settings.vave_stream_enabled),
        (settings.ivibet_enabled, "ivibet", IvibetSource, settings.ivibet_stream_enabled),
        (settings.national_casino_enabled, "national-casino", NationalCasinoSource, settings.national_casino_stream_enabled),
        (settings.bizzo_enabled, "bizzo", BizzoSource, settings.bizzo_stream_enabled),
        (settings.hellspin_enabled, "hellspin", HellSpinSource, settings.hellspin_stream_enabled),
        (settings.slotsgem_enabled, "slotsgem", SlotsGemSource, settings.slotsgem_stream_enabled),
        (settings.dragonslots_enabled, "dragonslots", DragonSlotsSource, settings.dragonslots_stream_enabled),
    )
    for enabled, name, collector, stream_enabled in platform_collectors:
        if enabled and selected(name):
            source = collector(settings, raw_repository=repository)
            source.stream_autostart = settings.autonomous_collection_enabled and stream_enabled
            sources.append(source)
    if settings.stake_api_key and selected("stake"):
        source = StakeSource(settings, raw_repository=repository)
        source.stream_autostart = settings.autonomous_collection_enabled and settings.stake_stream_enabled
        sources.append(source)
    for source in load_generic_sources(settings, raw_repository=repository):
        if selected(source.name):
            source.stream_autostart = settings.autonomous_collection_enabled and source.stream_autostart
            sources.append(source)
    source_names = [source.name for source in sources]
    if len(source_names) != len(set(source_names)):
        raise ValueError("Collector source names must be unique")
    service = ScannerService(
        repository, sources, settings.max_quote_age_seconds,
        settings.collection_max_parallel, settings.autonomous_collection_enabled,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if settings.demo_autoload:
            await service.refresh("demo")
        background_task: asyncio.Task | None = None

        if settings.refresh_interval_seconds > 0:
            async def refresh_loop() -> None:
                while True:
                    await asyncio.sleep(settings.refresh_interval_seconds)
                    await service.refresh()

            background_task = asyncio.create_task(refresh_loop())
        stream_tasks = [
            asyncio.create_task(service.run_stream(name))
            for name, source in service.sources.items()
            if getattr(source, "stream_autostart", False)
        ]
        yield
        tasks = ([background_task] if background_task else []) + stream_tasks
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task

    application = FastAPI(
        title="GoBet Scanner",
        version="0.1.0",
        description="Odds aggregation and arbitrage detection API. Demo data is explicitly marked.",
        lifespan=lifespan,
    )
    application.state.service = service
    application.state.settings = settings
    application.state.catalog = catalog or OddsApiIoBookmakerCatalog()
    application.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

    @application.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path in {"/docs", "/redoc"}:
            # FastAPI's interactive pages load Swagger/ReDoc assets from jsDelivr.
            response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data: https://fastapi.tiangolo.com; style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; connect-src 'self' ws: wss:; frame-ancestors 'none'"
        else:
            response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self' ws: wss:; frame-ancestors 'none'"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif request.url.path == "/" or request.url.path.startswith("/static/"):
            # UI shell must revalidate after every deploy; ETag turns this into cheap 304s.
            response.headers["Cache-Control"] = "no-cache"
        return response

    @application.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(BASE_DIR / "templates" / "index.html")

    @application.get("/api/v1/health")
    def health() -> dict:
        return service.health()

    @application.get("/api/v1/sources")
    def source_status() -> list[dict]:
        return service.sources_status()

    @application.post("/api/v1/refresh")
    async def refresh_all() -> list[dict]:
        return await service.refresh()

    @application.post("/api/v1/refresh/{source}")
    async def refresh_one(source: str) -> list[dict]:
        try:
            return await service.refresh(source)
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown source") from None

    @application.get("/api/v1/opportunities")
    def opportunities(
        bank: Decimal = Query(default=Decimal("1000"), gt=0, le=1_000_000_000),
        min_roi: Decimal = Query(default=Decimal("0"), ge=0, le=1000),
        max_age_seconds: int | None = Query(default=None, ge=1, le=86400),
        include_stale: bool = False,
        sport: str | None = Query(default=None, max_length=100),
        bookmaker: str | None = Query(default=None, max_length=120),
        market: str | None = Query(default=None, max_length=100),
    ) -> dict:
        now = datetime.now(UTC)
        items = service.opportunities(
            bank=bank,
            min_roi=min_roi,
            max_age_seconds=max_age_seconds or settings.max_quote_age_seconds,
            include_stale=include_stale,
            sport=sport,
            bookmaker=bookmaker,
            market=market,
        )
        return {
            "items": [serialize_opportunity(item, now) for item in items],
            "count": len(items),
            "filters": {
                "bank": float(bank),
                "min_roi": float(min_roi),
                "max_age_seconds": max_age_seconds or settings.max_quote_age_seconds,
                "include_stale": include_stale,
                "sport": sport,
                "bookmaker": bookmaker,
                "market": market,
            },
        }

    @application.get("/api/v1/collectors/raw-status")
    def collector_raw_status() -> dict:
        items = repository.raw_snapshot_status()
        return {"items": items, "count": len(items)}

    @application.get("/api/v1/bookmakers/catalog")
    async def bookmaker_catalog(
        search: str = Query(default="", max_length=120),
        active_only: bool = True,
        armenia_only: bool = False,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict:
        try:
            items = await application.state.catalog.items()
        except RuntimeError as error:
            raise HTTPException(status_code=503, detail=str(error)) from None
        verified = {name.casefold() for name in settings.armenia_bookmakers}
        query = search.casefold().strip()
        filtered = []
        for item in items:
            if active_only and not item["active"]:
                continue
            if query and query not in item["name"].casefold():
                continue
            is_verified = item["name"].casefold() in verified
            if armenia_only and not is_verified:
                continue
            filtered.append({**item, "armenia_availability": "verified_by_configuration" if is_verified else "unverified"})
        page = filtered[offset:offset + limit]
        return {
            "items": page, "count": len(page), "total": len(filtered),
            "offset": offset, "limit": limit,
            "armenia_note": "Provider listing does not prove access or legality in Armenia. Configure only independently verified bookmakers.",
        }

    @application.get("/api/v1/quotes")
    def latest_quotes(
        market: str | None = Query(default=None, max_length=100),
        sport: str | None = Query(default=None, max_length=100),
        bookmaker: str | None = Query(default=None, max_length=120),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict:
        items = service.latest_quotes(market=market, sport=sport, bookmaker=bookmaker, limit=limit)
        return {"items": [serialize_quote(quote) for quote in items], "count": len(items)}

    @application.get("/api/v1/events")
    def events() -> dict:
        items = service.events()
        return {"items": items, "count": len(items)}

    @application.get("/api/v1/express-picks")
    def express_picks(
        bookmaker: str = Query(default="Vbet", max_length=120),
        status: str = Query(default="any", pattern=r"^(any|live|prematch)$"),
        sport: str | None = Query(default=None, max_length=100),
        market: str | None = Query(default=None, max_length=100),
        count: int = Query(default=5, ge=2, le=10),
        odds_min: Decimal = Query(default=Decimal("1.01"), gt=1, le=1000),
        odds_max: Decimal = Query(default=Decimal("100"), gt=1, le=10000),
        target_odds: Decimal | None = Query(default=None, gt=1, le=10000),
        max_age_seconds: int = Query(default=900, ge=30, le=7200),
        max_overround: Decimal = Query(default=DEFAULT_MAX_OVERROUND, ge=Decimal("1.01"), le=Decimal(2)),
    ) -> dict:
        if odds_min > odds_max:
            raise HTTPException(status_code=422, detail="odds_min must be less than or equal to odds_max")
        return pick_express(
            service.index.all_quotes(),
            bookmaker=bookmaker,
            status=status,
            sport=sport,
            market=market,
            count=count,
            odds_min=odds_min,
            odds_max=odds_max,
            target_odds=target_odds,
            max_age_seconds=max_age_seconds,
            max_overround=max_overround,
        )

    @application.get("/api/v1/bookmakers")
    def bookmakers() -> dict:
        items = repository.bookmakers()
        return {"items": items, "count": len(items)}

    def authorize_ingest(source: str, token: str | None) -> None:
        if not source or len(source) > 64 or not all(character.isalnum() or character in "-_" for character in source):
            raise HTTPException(status_code=422, detail="Invalid source name")
        if not settings.ingest_token:
            raise HTTPException(status_code=503, detail="INGEST_TOKEN is not configured")
        if not token or not hmac.compare_digest(token, settings.ingest_token):
            raise HTTPException(status_code=401, detail="Invalid ingest token")

    def validated_quotes(source: str, payload: list[QuoteInput]) -> list[Quote]:
        quotes = [item.to_quote(source) for item in payload]
        keys = [quote_key(quote) for quote in quotes]
        if len(keys) != len(set(keys)):
            raise HTTPException(status_code=409, detail="Duplicate quote key in payload")
        return quotes

    @application.post("/api/v1/sources/{source}/quotes", status_code=200)
    async def ingest_quotes(
        source: str,
        payload: list[QuoteInput] = Body(min_length=1, max_length=10000),
        x_ingest_token: str | None = Header(default=None),
    ) -> dict:
        authorize_ingest(source, x_ingest_token)
        try:
            return await service.ingest_snapshot(source, validated_quotes(source, payload))
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="Conflicting quote data") from None

    @application.post("/api/v1/sources/{source}/quotes:incremental", status_code=200)
    async def ingest_incremental(
        source: str,
        payload: list[QuoteInput] = Body(min_length=1, max_length=10000),
        replace_boards: bool = False,
        x_ingest_token: str | None = Header(default=None),
    ) -> dict:
        authorize_ingest(source, x_ingest_token)
        result = await service.ingest_incremental(validated_quotes(source, payload), replace_boards=replace_boards)
        return {"source": source, "status": "ok", **result}

    @application.websocket("/api/v1/stream")
    async def opportunities_stream(websocket: WebSocket) -> None:
        await websocket.accept()
        queue = service.broker.subscribe()
        try:
            await websocket.send_json({
                "type": "snapshot", "version": service.broker.version,
                "time": datetime.now(UTC).isoformat(),
            })
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=20)
                    await websocket.send_json(message)
                except TimeoutError:
                    await websocket.send_json({"type": "heartbeat", "time": datetime.now(UTC).isoformat()})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            service.broker.unsubscribe(queue)

    return application


app = create_app()

"""FastAPI application factory.

``create_app()`` builds the app from settings. On startup it opens (and migrates) the SQLite
database under the configured data root. Tests inject a temporary engine and disk guard.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import cast

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import Engine

from bip import __version__
from bip.acquisition.fetcher import Transport as FetchTransport
from bip.api.deps import AppContext
from bip.api.errors import install_error_handlers
from bip.api.lifecycle import RestartController
from bip.api.middleware import BodySizeLimitMiddleware, SecurityHeadersMiddleware
from bip.api.protection import ProtectionMiddleware
from bip.api.routes import (
    classification,
    auth,
    chains,
    clusters,
    curation,
    dashboard,
    detective,
    discovery,
    entities,
    graph_connections,
    health,
    ingestion,
    intel,
    intelligence,
    investigations,
    ml,
    provider_intel,
    providers,
    research,
    settings_route,
    setup,
    sources,
    strategies,
    system,
    wallets,
    watchlists,
    web,
    web_intel,
)
from bip.config.settings import Environment, Settings, load_settings
from bip.config.store import EffectiveSettings, LayeredEnviron, store_for
from bip.core.exceptions import ConfigurationError
from bip.core.logging import get_logger
from bip.db.engine import create_db_engine
from bip.db.errors import DatabaseError
from bip.db.repository import Repository
from bip.discovery.delivery import AlertDispatcher
from bip.discovery.expansion import ExpansionEngine
from bip.discovery.notify import ExternalChannel
from bip.discovery.review import ReviewService
from bip.discovery.service import DiscoveryService
from bip.discovery.telegram import TelegramChannel
from bip.entities.cases import CaseService
from bip.entities.labels import EntityLabelService
from bip.entities.relationships import RelationshipService
from bip.ingest.backfill import Backfill, GapRecovery
from bip.ingest.collector import ChainCollector
from bip.ingest.solana_collector import SolanaCollector
from bip.ingest.wallet import WalletIngestor
from bip.intel.memory import MemoryService
from bip.intel.service import IntelligenceService
from bip.intel.verify import Corroborator
from bip.ml.labels import LabelStore
from bip.ml.service import ClassificationService
from bip.ml.signal_ranking import SignalRanking
from bip.ml.training import Trainer
from bip.ops.backup import BackupService
from bip.ops.jobs import build_jobs
from bip.ops.metrics import ApiMetrics, MetricsMiddleware
from bip.ops.scheduler import Scheduler
from bip.providers.intelligence import ProbeStore
from bip.providers.prober import Prober
from bip.providers.registry import Registry, default_registry
from bip.providers.state import ProviderStateStore
from bip.research.engine import ResearchManager
from bip.research.llm import LLMProvider, build_provider
from bip.router.router import ProviderRouter
from bip.rpc.transport import HttpsTransport, Transport
from bip.security.auth import AuthService
from bip.security.bootstrap import FirstAdminCode
from bip.security.secrets import read_secret
from bip.sources.client import SourceClient
from bip.sources.client import Transport as SourceTransport
from bip.sources.service import SourcesService
from bip.storage.disk_guard import DiskGuard, guard_from_settings
from bip.web.service import FeedService
from bip.web_intel.service import WebIntelService
from bip.web.transport import HardenedFetchTransport

API_PREFIX = "/api/v1"
log = get_logger("bip.api")

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def require_safe_exposure(cfg: Settings) -> None:
    """Refuse to start an unauthenticated API on a non-loopback address.

    ``auth.mode = disabled`` is the single-user local prototype. Binding it to a reachable
    address would publish every endpoint, including the ones that contact providers, to anyone
    who can connect.
    """
    if (
        cfg.api.unix_socket is None  # a socket has no network address: filesystem modes decide
        and cfg.api.host not in _LOOPBACK_HOSTS
        and cfg.auth.mode != "required"
        and not cfg.auth.allow_insecure_bind
    ):
        raise ConfigurationError(
            f"BIP_API__HOST={cfg.api.host!r} is reachable from other machines but authentication "
            "is off. Set BIP_AUTH__MODE=required (and create a user with python -m "
            "bip.tools.users), or bind to 127.0.0.1."
        )


def _default_origin(repo: Repository) -> str:
    counts = repo.counts()
    held = any(
        counts.get(k, 0) for k in ("transactions_stored", "transfers_stored", "wallets_stored")
    )
    return "unknown" if held else "live_network"


def _external_channels(
    cfg: Settings,
    environ: Mapping[str, str] | None,
    injected: Mapping[str, ExternalChannel] | None,
    setup_report: EffectiveSettings | None = None,
) -> dict[str, ExternalChannel]:
    """External alert channels that are enabled. Telegram needs its bot token as a secret; the
    app refuses to start when the environment enables it without one, rather than drop alerts
    silently. When the Setup page enabled it, the channel is skipped with a warning instead, so a
    browser change can never stop the API from starting."""
    if not cfg.alerts.telegram_enabled:
        return {}
    if injected is not None:
        return dict(injected)
    token = read_secret("BIP_TELEGRAM_BOT_TOKEN", environ)
    if token is None:
        from_setup = setup_report is not None and "alerts" in setup_report.applied
        if from_setup:
            log.warning("telegram enabled on the setup page but no bot token is set; skipped")
            return {}
        raise ConfigurationError("telegram enabled but BIP_TELEGRAM_BOT_TOKEN is not set")
    chat_id = cfg.alerts.telegram_chat_id
    assert chat_id is not None  # noqa: S101 - AlertSettings requires it when enabled
    channel = TelegramChannel(token, chat_id, HttpsTransport(use_env_proxy=cfg.rpc.use_env_proxy))
    return {channel.name: channel}


def create_app(
    settings: Settings | None = None,
    *,
    engine: Engine | None = None,
    disk_guard: DiskGuard | None = None,
    transport: Transport | None = None,
    registry: Registry | None = None,
    environ: Mapping[str, str] | None = None,
    rpc_sleep: Callable[[float], None] | None = None,
    data_origin: str | None = None,
    llm_provider: LLMProvider | None = None,
    alert_channels: Mapping[str, ExternalChannel] | None = None,
    restart: RestartController | None = None,
    setup_report: EffectiveSettings | None = None,
    web_transport: FetchTransport | None = None,
    source_transport: SourceTransport | None = None,
) -> FastAPI:
    """Build the app. Tests inject ``engine``, ``disk_guard``, ``transport``, ``environ`` and
    ``alert_channels``; in normal use the transport is the real hardened HTTPS client."""
    cfg = settings if settings is not None else load_settings()
    require_safe_exposure(cfg)
    metrics = ApiMetrics()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        db = engine if engine is not None else create_db_engine(cfg)
        guard = disk_guard if disk_guard is not None else guard_from_settings(cfg)
        repo = Repository(db)
        if data_origin is not None:
            # e.g. "offline_fixture": stored with the data so every view can label it
            repo.set_meta("data_origin", data_origin)
        elif cfg.env != Environment.TEST and not repo.get_meta("data_origin"):
            # Review decisions become ground truth only on data marked live_network (fail
            # closed), so the marker is set with care: the operator's BIP_DATA_ORIGIN if given;
            # else live_network only for an empty database, which a normal launch fills from real
            # providers; else "unknown" (a seeded or copied database is never assumed real).
            # Fixture tools pass their own origin above; test apps mark nothing.
            repo.set_meta("data_origin", cfg.data_origin or _default_origin(repo))
        store = store_for(cfg)
        layered = LayeredEnviron(os.environ if environ is None else environ, store)
        external = _external_channels(cfg, layered, alert_channels, setup_report)
        reg = registry if registry is not None else default_registry()
        state = ProviderStateStore(repo)
        router = ProviderRouter(
            reg,
            cfg,
            transport
            if transport is not None
            else HttpsTransport(use_env_proxy=cfg.rpc.use_env_proxy),
            state,
            environ=layered,
            sleep=rpc_sleep if rpc_sleep is not None else time.sleep,
        )
        app.state.bip = AppContext(
            settings=cfg,
            repo=repo,
            disk_guard=guard,
            registry=reg,
            provider_state=state,
            router=router,
            ingestor=WalletIngestor(router, repo, cfg),
            ingest_lock=threading.Lock(),
            intel=IntelligenceService(repo, cfg),
            corroborator=Corroborator(repo, reg, router),
            analysis_lock=threading.Lock(),
            verify_lock=threading.Lock(),
            prober=Prober(reg, router, cfg.probe, states=state.states),
            probe_store=ProbeStore(repo, reg),
            probe_lock=threading.Lock(),
            classifier=ClassificationService(repo, cfg),
            labels=LabelStore(repo, min_labelled_wallets=cfg.ml.min_labelled_wallets),
            trainer=Trainer(repo, cfg),
            research=cast(ResearchManager, None),  # set below (needs the context)
            train_lock=threading.Lock(),
            discovery=DiscoveryService(repo, cfg, external_channels=tuple(external)),
            discovery_lock=threading.Lock(),
            auth=AuthService(repo, cfg.auth),
            metrics=metrics,
            backups=BackupService(cfg),
            started_monotonic=time.monotonic(),
            relationships=RelationshipService(repo, cfg),
            collector=ChainCollector(router, repo, cfg),
            solana_collector=SolanaCollector(router, repo, cfg),
            backfill=Backfill(router, repo, cfg),
            gap_recovery=GapRecovery(router, repo, cfg),
            memory=MemoryService(repo, cfg.memory),
            review=cast(ReviewService, None),  # set below (shared with the expansion engine)
            ranking=cast(SignalRanking, None),
            expansion=cast(ExpansionEngine, None),
            entity_labels=EntityLabelService(
                repo,
                separate_reviewer=cfg.auth.mode == "required",
                ai_concurrency=cfg.ai.max_concurrent,
            ),
            cases=CaseService(repo),
            scheduler=None,
            dispatcher=AlertDispatcher(repo, cfg.alerts, external) if external else None,
            config_store=store,
            environ=layered,
            config_loaded_at=datetime.now(UTC).isoformat(),
            restart=restart,
            setup_report=setup_report,
        )
        ctx = app.state.bip
        ctx.web = FeedService(
            repo,
            cfg.web,
            web_transport
            if web_transport is not None
            else HardenedFetchTransport(
                HttpsTransport(use_env_proxy=cfg.rpc.use_env_proxy),
                max_bytes=cfg.web.max_feed_bytes,
            ),
        )
        ctx.sources = SourcesService(
            repo,
            cfg.sources,
            SourceClient(
                reg,
                state,
                source_transport
                if source_transport is not None
                else HttpsTransport(use_env_proxy=cfg.rpc.use_env_proxy),
                layered,
                cfg.sources,
            ),
        )
        if cfg.auth.mode == "required" and not ctx.auth.has_users():
            ctx.first_admin = FirstAdminCode(store.directory)
            log.warning(
                "no users exist: create the first administrator on the sign-in page with the "
                "one-time code in %s (or run python -m bip.tools.users)",
                ctx.first_admin.ensure(),
            )
        ctx.review = ReviewService(repo)
        ctx.ranking = SignalRanking(repo, ctx.review, cfg.ml)
        ctx.expansion = ExpansionEngine(repo, cfg, ctx.discovery, ctx.review)
        resolved_llm = llm_provider or build_provider(cfg.ai, layered)
        ctx.research = ResearchManager(ctx, resolved_llm)
        ctx.web_intel = WebIntelService(ctx.repo, cfg, llm_provider=resolved_llm)
        if cfg.workers.enabled:
            ctx.scheduler = Scheduler(
                repo,
                build_jobs(ctx, ctx.backups),
                poll_seconds=cfg.workers.poll_seconds,
                max_backoff=timedelta(hours=cfg.workers.max_backoff_hours),
            )
            ctx.scheduler.start()
        try:  # runs interrupted by a restart are marked failed, never resumed silently
            ctx.research.recover()
        except DatabaseError as exc:  # the API must still start and report the database state
            log.warning("could not recover research runs at startup: %s", exc)
        try:
            yield
        finally:
            if ctx.scheduler is not None:
                ctx.scheduler.stop()
            ctx.research.shutdown()
            if engine is None:
                db.dispose()

    app = FastAPI(
        title="BIP API",
        version=__version__,
        lifespan=lifespan,
        docs_url=f"{API_PREFIX}/docs",
        openapi_url=f"{API_PREFIX}/openapi.json",
        redoc_url=None,
    )
    install_error_handlers(app)
    app.include_router(health.liveness_router)
    for module in (
        auth,
        provider_intel,  # before `providers`: its static /providers/... paths must match first
        health,
        system,
        chains,
        dashboard,
        providers,
        wallets,
        watchlists,
        investigations,
        settings_route,
        ingestion,
        intel,
        intelligence,
        detective,
    discovery,
        entities,
        graph_connections,
        clusters,
        ml,
        research,
        strategies,
        curation,
        setup,
        sources,
        web,
        web_intel,
        classification,
    ):
        app.include_router(module.router, prefix=API_PREFIX)

    required = cfg.auth.mode == "required"
    # Innermost first (each call wraps the previous): protection, CORS, body limit, headers.
    app.add_middleware(ProtectionMiddleware, settings=cfg, prefix=API_PREFIX)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(cfg.api.cors_origins),
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        # granted to the exact cors_origins only; a foreign page never gets a preflight for these
        allow_headers=["Content-Type", "X-BIP-Client", *(["X-CSRF-Token"] if required else [])],
        allow_credentials=required,
    )
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=cfg.api.max_request_bytes)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(MetricsMiddleware, metrics=metrics)
    return app

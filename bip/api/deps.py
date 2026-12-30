"""Request-scoped dependencies backed by ``app.state``."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Request

from bip.api.lifecycle import RestartController
from bip.config.settings import Settings
from bip.config.store import ConfigStore, EffectiveSettings, LayeredEnviron
from bip.db.repository import Repository
from bip.discovery.delivery import AlertDispatcher
from bip.discovery.expansion import ExpansionEngine
from bip.discovery.review import ReviewService
from bip.discovery.service import DiscoveryService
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
from bip.ops.metrics import ApiMetrics
from bip.ops.scheduler import Scheduler
from bip.providers.intelligence import ProbeStore
from bip.providers.prober import Prober
from bip.providers.registry import Registry
from bip.providers.state import ProviderStateStore
from bip.research.engine import ResearchManager
from bip.router.router import ProviderRouter
from bip.security.auth import AuthService
from bip.security.bootstrap import FirstAdminCode
from bip.sources.service import SourcesService
from bip.storage.disk_guard import DiskGuard
from bip.web.service import FeedService
from bip.web_intel.service import WebIntelService

WRITE_RESERVE_BYTES = 64 * 1024
"""Headroom each write request must have under the disk guard."""


INGEST_RESERVE_BYTES = 8 * 1024 * 1024
"""Headroom an ingestion run must have (raw payloads plus normalized rows)."""


@dataclass(slots=True)
class AppContext:
    settings: Settings
    repo: Repository
    disk_guard: DiskGuard
    registry: Registry
    provider_state: ProviderStateStore
    router: ProviderRouter
    ingestor: WalletIngestor
    ingest_lock: threading.Lock
    intel: IntelligenceService
    corroborator: Corroborator
    analysis_lock: threading.Lock
    verify_lock: threading.Lock
    prober: Prober
    probe_store: ProbeStore
    probe_lock: threading.Lock
    classifier: ClassificationService
    labels: LabelStore
    trainer: Trainer
    research: ResearchManager
    train_lock: threading.Lock
    discovery: DiscoveryService
    discovery_lock: threading.Lock
    auth: AuthService
    metrics: ApiMetrics
    backups: BackupService
    started_monotonic: float
    relationships: RelationshipService
    collector: ChainCollector
    solana_collector: SolanaCollector
    backfill: Backfill
    gap_recovery: GapRecovery
    memory: MemoryService
    review: ReviewService
    ranking: SignalRanking
    expansion: ExpansionEngine
    entity_labels: EntityLabelService
    cases: CaseService
    scheduler: Scheduler | None
    config_store: ConfigStore
    environ: LayeredEnviron
    """The process environment layered over setup-page secrets (ADR-056), read live."""
    config_loaded_at: str
    """When the running settings were loaded (ISO 8601); later setup changes are pending."""
    dispatcher: AlertDispatcher | None = None
    """External alert delivery; set only when a channel such as Telegram is enabled."""
    restart: RestartController | None = None
    setup_report: EffectiveSettings | None = None
    sources: SourcesService | None = None
    """Keyed REST integrations (always set by ``create_app``)."""
    web: FeedService | None = None
    web_intel: WebIntelService | None = None
    """Owner-configured web feeds (always set by ``create_app``)."""
    first_admin: FirstAdminCode | None = None
    """Set while sign-in is required and no user exists (``POST /auth/bootstrap``)."""
    setup_cleared: set[str] = field(default_factory=set[str])
    """Setup entries cleared since the settings were loaded (pending until a restart)."""
    chain_ingest_locks: dict[str, threading.Lock] = field(default_factory=dict)

    def chain_lock(self, chain: str) -> threading.Lock:
        lock = self.chain_ingest_locks.get(chain)
        if lock is None:
            lock = threading.Lock()
            self.chain_ingest_locks[chain] = lock
        return lock


def get_context(request: Request) -> AppContext:
    ctx: AppContext = request.app.state.bip
    return ctx


Context = Annotated[AppContext, Depends(get_context)]


def require_write_capacity(ctx: Context) -> AppContext:
    """Raise StorageLimitError (-> 507) if the disk guard refuses a small write."""
    ctx.disk_guard.require(WRITE_RESERVE_BYTES)
    return ctx


WritableContext = Annotated[AppContext, Depends(require_write_capacity)]

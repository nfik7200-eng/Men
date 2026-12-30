"""Tests for Part A scanning concurrency, SQLite lock resilience, and gap backfill."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

from sqlalchemy.exc import OperationalError

from bip.config.settings import Settings
from bip.db.checkpoints import CheckpointStore, CoverageStatus, StreamRef
from bip.db.engine import create_db_engine
from bip.db.repository import Repository
from bip.ingest.gap_backfill import load_recorded_gaps
from bip.ops.scheduler import Job, Scheduler


def test_scheduler_independent_lanes_run_concurrently(tmp_path: Path) -> None:
    cfg = Settings(data_root=tmp_path)
    repo = Repository(create_db_engine(cfg))
    entered_default = threading.Event()
    release_default = threading.Event()
    scan_ran = threading.Event()

    def slow_default() -> str:
        entered_default.set()
        release_default.wait(timeout=5.0)
        return "done"

    def fast_scan() -> str:
        scan_ran.set()
        return "scanned"

    clock_now = [datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)]
    sched = Scheduler(
        repo,
        [
            Job("ml_train", timedelta(minutes=60), slow_default, lane="default"),
            Job("chain_scan", timedelta(minutes=1), fast_scan, lane="scan:ethereum"),
        ],
        clock=lambda: clock_now[0],
        poll_seconds=0.05,
    )
    clock_now[0] = clock_now[0] + timedelta(minutes=5)
    sched.start()
    try:
        assert entered_default.wait(timeout=2.0), "default lane did not start"
        # Even while ml_train is blocked inside default lane, scan:ethereum must run immediately
        assert scan_ran.wait(timeout=2.0), "scan:ethereum was blocked by default lane!"
    finally:
        release_default.set()
        sched.stop(timeout=3.0)


def test_repository_tx_retries_transient_sqlite_lock(tmp_path: Path) -> None:
    cfg = Settings(data_root=tmp_path)
    engine = create_db_engine(cfg)
    repo = Repository(engine)

    attempts = {"count": 0}
    real_begin = engine.begin

    def flaky_begin():
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise OperationalError("BEGIN", {}, Exception("database is locked"))
        return real_begin()

    engine.begin = flaky_begin  # type: ignore[method-assign]
    with repo.transaction() as conn:
        assert conn is not None
    assert attempts["count"] == 3


def test_load_recorded_gaps_includes_incomplete_ranges(tmp_path: Path) -> None:
    cfg = Settings(data_root=tmp_path)
    repo = Repository(create_db_engine(cfg))
    store = CheckpointStore(repo)
    store.record_range(
        StreamRef("ethereum", "collector"),
        100,
        105,
        CoverageStatus.INCOMPLETE,
        decoder_version="3",
        reason="over cap",
    )
    gaps = load_recorded_gaps(repo, "ethereum")
    assert any(g.first == 100 and g.last == 105 for g in gaps)

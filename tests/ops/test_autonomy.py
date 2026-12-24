"""Unit tests for Phase 1 (Ethereum max_lag_blocks) and Phase 2 autonomous jobs."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import insert, select, text

from bip.api.app import create_app
from bip.config import load_settings
from bip.db import schema
from bip.db.engine import create_db_engine
from bip.db.types import utcnow
from bip.ml.labels import LabelIn, LabelStore
from bip.ops.autonomy import (
    WATCHDOG_DETECTOR_ID,
    WATCHDOG_RULE_NAME,
    run_auto_promote,
    run_auto_research,
    run_freshness_watchdog,
    run_provider_health,
)
from bip.ops.jobs import build_jobs
from bip.research.llm import LLMStatus
from tests.security.helpers import Rig
from tests.stage2.fakes import addr, h32


class _FakeLLM:
    name = "ollama"
    model = "qwen3-test"

    def __init__(self) -> None:
        self.calls = 0

    def status(self) -> LLMStatus:
        return LLMStatus("ollama", self.model, True, "ok")

    def generate(self, system: str, user: str, *, timeout_s: float, max_bytes: int) -> str:
        self.calls += 1
        return json.dumps(
            {
                "executive_summary": "Observed activity summarized from stored claims.",
                "interpretations": [],
                "hypotheses": [],
                "next_steps": ["Monitor wallet activity on next refresh."],
            }
        )


def _insert_signal(
    ctx,
    *,
    key: str,
    chain: str = "ethereum",
    subject_kind: str = "wallet",
    subject_ref: str,
    score: float = 80.0,
    confidence: float = 0.8,
    severity: str = "high",
    status: str = "open",
    detector_id: str = "new_token_activity",
    title: str = "High activity token wallet",
) -> int:
    now = utcnow()
    with ctx.repo.transaction() as conn:
        pk = conn.execute(
            insert(schema.signals).values(
                signal_key=key,
                detector_id=detector_id,
                detector_version="1",
                family="tokens",
                chain=chain,
                subject_kind=subject_kind,
                subject_ref=subject_ref,
                title=title,
                severity=severity,
                confidence=confidence,
                score=score,
                status=status,
                explanation_json="{}",
                evidence_json="[]",
                coverage_json="{}",
                observed_at=now,
                first_seen_at=now,
                last_seen_at=now,
                occurrences=1,
                expires_at=now + timedelta(days=7),
            )
        ).inserted_primary_key
        assert pk is not None
        return int(pk[0])


def test_ethereum_collector_jumps_to_head_and_records_gap_when_lag_exceeds_max(tmp_path: Path) -> None:
    rig = Rig(
        tmp_path,
        mode="disabled",
        settings={"collector": {"blocks_per_run": 5, "max_lag_blocks": 50}},
    )
    try:
        with TestClient(rig.app):
            ctx = rig.app.state.bip
            finalized = rig.eth.head - 64
            old_cursor = finalized - 500
            ctx.repo.set_meta("collector:ethereum:last_block", str(old_cursor))
            ctx.repo.set_meta("collector:ethereum:last_block_hash", h32(0x999))

            m = ctx.collector.run()
            assert m["status"] == "succeeded"
            assert m["gap_recorded"] is not None
            assert m["gap_recorded"]["from_block"] == old_cursor + 1
            assert m["gap_recorded"]["to_block"] == finalized - 5
            assert m["gap_recorded"]["reason"] == "lag exceeded max_lag_blocks"
            assert m["first_block"] == finalized - 4
            assert m["last_block"] == finalized
            assert m["lag_blocks"] == 0

            with rig.engine.connect() as conn:
                skipped = conn.execute(
                    text(
                        "SELECT from_pos, to_pos, status, reason FROM coverage_ranges "
                        "WHERE chain = 'ethereum' AND status = 'skipped'"
                    )
                ).fetchall()
            assert len(skipped) >= 1
            assert skipped[0][0] == old_cursor + 1
            assert skipped[0][1] == finalized - 5
            st = ctx.collector.status()
            assert st["limits"]["max_lag_blocks"] == 50
            assert len(st["coverage_gaps"]) >= 1
    finally:
        rig.dispose()


def test_ethereum_collector_does_not_jump_within_max_lag(tmp_path: Path) -> None:
    rig = Rig(
        tmp_path,
        mode="disabled",
        settings={"collector": {"blocks_per_run": 5, "max_lag_blocks": 500}},
    )
    try:
        with TestClient(rig.app):
            ctx = rig.app.state.bip
            finalized = rig.eth.head - 64
            old_cursor = finalized - 10
            ctx.repo.set_meta("collector:ethereum:last_block", str(old_cursor))

            m = ctx.collector.run()
            assert m["status"] == "succeeded"
            assert m["gap_recorded"] is None
            assert m["first_block"] == old_cursor + 1
            assert m["last_block"] == old_cursor + 5
            assert m["lag_blocks"] == 5
    finally:
        rig.dispose()


def test_auto_promote_respects_thresholds_dedup_and_caps(tmp_path: Path) -> None:
    rig = Rig(
        tmp_path,
        mode="disabled",
        settings={
            "workers": {
                "auto_promote_enabled": True,
                "auto_promote_min_score": 65.0,
                "auto_promote_min_confidence": 0.4,
                "auto_promote_max_per_run": 2,
                "auto_promote_max_watchlist_entries": 3,
            }
        },
    )
    try:
        with TestClient(rig.app):
            ctx = rig.app.state.bip
            a1, a2, a3, a4 = addr(0x11), addr(0x22), addr(0x33), addr(0x44)
            _insert_signal(ctx, key="s1", subject_ref=a1, score=90.0, confidence=0.9)
            _insert_signal(ctx, key="s2", subject_ref=a2, score=80.0, confidence=0.7)
            _insert_signal(ctx, key="s3", subject_ref=a3, score=75.0, confidence=0.6)
            _insert_signal(ctx, key="s4", subject_ref=a4, score=50.0, confidence=0.9)
            _insert_signal(ctx, key="s5", subject_ref=a1, score=85.0, confidence=0.8)
            _insert_signal(ctx, key="s6", subject_kind="asset", subject_ref="ethereum", score=95.0)

            r1 = run_auto_promote(ctx)
            assert r1["promoted"] == 2
            assert r1["total_entries"] == 2
            assert r1["skipped_cap"] is False

            r2 = run_auto_promote(ctx)
            assert r2["promoted"] == 1
            assert r2["skipped_existing"] == 1
            assert r2["total_entries"] == 3

            r3 = run_auto_promote(ctx)
            assert r3["promoted"] == 0
            assert r3["skipped_cap"] is True
    finally:
        rig.dispose()


def test_auto_research_runs_bounded_with_mocked_llm_and_cooldown(tmp_path: Path) -> None:
    fake_llm = _FakeLLM()
    cfg = load_settings(
        data_root=tmp_path / "data",
        env="test",
        auth={"mode": "disabled"},
        ai={"provider": "ollama", "ollama_model": "qwen3-test"},
        workers={
            "auto_research_enabled": True,
            "auto_research_max_per_run": 1,
            "auto_research_min_score": 65.0,
            "auto_research_cooldown_hours": 24,
        },
    )
    engine = create_db_engine(cfg)
    app = create_app(cfg, engine=engine, llm_provider=fake_llm)
    try:
        with TestClient(app):
            ctx = app.state.bip
            a1, a2 = addr(0xA1), addr(0xA2)
            _insert_signal(ctx, key="r1", subject_ref=a1, score=92.0)
            _insert_signal(ctx, key="r2", subject_ref=a2, score=70.0)

            t0 = utcnow()
            res1 = run_auto_research(ctx, now=t0)
            assert res1["started"] == 1
            assert res1["completed"] == 1
            assert res1["use_llm"] is True
            assert len(res1["run_keys"]) == 1
            assert fake_llm.calls >= 1

            res2 = run_auto_research(ctx, now=t0 + timedelta(minutes=5))
            assert res2["skipped_cooldown"] == 1
            assert res2["started"] == 1
            assert res2["completed"] == 1

            res3 = run_auto_research(ctx, now=t0 + timedelta(minutes=10))
            assert res3["started"] == 0
            assert res3["skipped_cooldown"] == 2
    finally:
        engine.dispose()


def test_provider_health_probe_checks_configured_providers(tmp_path: Path) -> None:
    rig = Rig(tmp_path, mode="disabled")
    try:
        with TestClient(rig.app):
            ctx = rig.app.state.bip
            res = run_provider_health(ctx)
            assert res["checked"] >= 1
            assert res["healthy"] >= 1
            with rig.engine.connect() as conn:
                hc = conn.execute(select(schema.provider_health_checks)).fetchall()
                obs = conn.execute(select(schema.network_observations)).fetchall()
            assert len(hc) == res["checked"]
            assert len(obs) == res["healthy"]
    finally:
        rig.dispose()


def test_freshness_watchdog_alerts_when_stale_and_deduplicates(tmp_path: Path) -> None:
    rig = Rig(
        tmp_path,
        mode="disabled",
        settings={
            "workers": {
                "freshness_watchdog_enabled": True,
                "freshness_stale_hours": 6,
                "freshness_alert_cooldown_hours": 6,
            }
        },
    )
    try:
        with TestClient(rig.app):
            ctx = rig.app.state.bip
            now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)

            with ctx.repo.transaction() as conn:
                conn.execute(
                    insert(schema.blocks).values(
                        chain="ethereum",
                        block_number=100,
                        slot=None,
                        block_hash=h32(0x100),
                        parent_hash=h32(0x99),
                        block_time=now - timedelta(minutes=10),
                        tx_count=1,
                        finality="finalized",
                        provenance_json="{}",
                        stored_at=now - timedelta(minutes=10),
                    )
                )

            r1 = run_freshness_watchdog(ctx, now=now)
            assert r1["stale_chains"] == ["solana"]
            assert r1["alerts_created"] == 1
            assert r1["status_by_chain"]["ethereum"]["stale"] is False
            assert r1["status_by_chain"]["solana"]["alert"] == "created"

            r2 = run_freshness_watchdog(ctx, now=now + timedelta(minutes=30))
            assert r2["stale_chains"] == ["solana"]
            assert r2["alerts_created"] == 0
            assert r2["status_by_chain"]["solana"]["alert"] == "cooldown"

            rules = [r for r in ctx.discovery.list_rules() if r["name"] == WATCHDOG_RULE_NAME]
            assert len(rules) == 1
            with rig.engine.connect() as conn:
                alerts = conn.execute(select(schema.alerts)).fetchall()
                wd_sigs = conn.execute(
                    select(schema.signals).where(schema.signals.c.detector_id == WATCHDOG_DETECTOR_ID)
                ).fetchall()
            assert len(alerts) == 1
            assert len(wd_sigs) == 1
    finally:
        rig.dispose()


def test_build_jobs_registers_autonomy_jobs_only_when_enabled(tmp_path: Path) -> None:
    rig_off = Rig(tmp_path / "off", mode="disabled")
    try:
        with TestClient(rig_off.app):
            ctx = rig_off.app.state.bip
            names = {j.name for j in build_jobs(ctx, ctx.backups)}
            for jn in ("auto_promote", "auto_research", "provider_health", "freshness_watchdog"):
                assert jn not in names
    finally:
        rig_off.dispose()

    rig_on = Rig(
        tmp_path / "on",
        mode="disabled",
        settings={
            "workers": {
                "auto_promote_enabled": True,
                "auto_research_enabled": True,
                "provider_health_enabled": True,
                "freshness_watchdog_enabled": True,
            }
        },
    )
    try:
        with TestClient(rig_on.app):
            ctx = rig_on.app.state.bip
            names = {j.name for j in build_jobs(ctx, ctx.backups)}
            for jn in ("auto_promote", "auto_research", "provider_health", "freshness_watchdog"):
                assert jn in names
    finally:
        rig_on.dispose()


def test_auto_promote_prunes_verified_contracts_but_keeps_confirmed_eoas(tmp_path: Path) -> None:
    rig = Rig(tmp_path, mode="disabled", settings={"workers": {"auto_promote_enabled": True}})
    try:
        with TestClient(rig.app):
            ctx = rig.app.state.bip
            eoa, contract = addr(0x11), addr(0x22)
            _insert_signal(ctx, key="s1", subject_ref=eoa, score=90.0, confidence=0.9)
            _insert_signal(ctx, key="s2", subject_ref=contract, score=80.0, confidence=0.9)
            assert run_auto_promote(ctx)["promoted"] == 2

            LabelStore(ctx.repo).add(
                [
                    LabelIn(
                        chain="ethereum",
                        address=a,
                        label="smart_contract",
                        value=value,
                        status="verified",
                        source="test",
                        observed_at=utcnow(),
                    )
                    for a, value in ((eoa, False), (contract, True))
                ]
            )
            result = run_auto_promote(ctx)
            assert result["pruned_contracts"] == 1
            wl = ctx.repo.get_watchlist(result["watchlist_id"])
            assert [e.address.lower() for e in wl.entries] == [eoa.lower()]
    finally:
        rig.dispose()

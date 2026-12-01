"""BigQuery public Ethereum dataset: fixed templates, dry-run gate, byte caps, monthly ledger.

All traffic goes to a fake transport standing in for Google's OAuth and BigQuery endpoints. The
service account key is generated per test run; it is never a real credential.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient
from sqlalchemy import Engine, insert

from bip.api.access import required_role
from bip.api.app import create_app
from bip.config import Settings, load_settings
from bip.db import schema
from bip.db.engine import create_db_engine
from bip.db.repository import Repository
from bip.providers.registry import default_registry
from bip.providers.state import ProviderStateStore
from bip.sources import bigquery
from bip.sources.client import SourceClient, SourceError
from bip.sources.service import SourcesService
from tests.api.conftest import roomy_guard
from tests.sources.fakes import Call, FakeRestTransport, ok

API = "/api/v1"
ENV = "BIP_PROVIDER_GCP_SERVICE_ACCOUNT"
WALLET = "0x00000000000000000000000000000000000000aa"
TOKEN = "ya29.test-access-token-0123456789"
QUERIES = "bigquery.googleapis.com/bigquery/v2/projects/bip-test-project/queries"
GiB = 1024**3


@pytest.fixture(scope="module")
def private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def sa_json(private_key: rsa.RSAPrivateKey) -> str:
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return json.dumps(
        {
            "type": "service_account",
            "project_id": "bip-test-project",
            "private_key_id": "abc123",
            "private_key": pem,
            "client_email": "bip-reader@bip-test-project.iam.gserviceaccount.com",
            "token_uri": "https://oauth2.googleapis.com/token",
        },
        indent=2,
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(data_root=tmp_path / "data", env="test")


@pytest.fixture
def engine(settings: Settings) -> Iterator[Engine]:
    e = create_db_engine(settings)
    yield e
    e.dispose()


def make(
    engine: Engine, settings: Settings, transport: FakeRestTransport, environ: dict[str, str]
) -> SourcesService:
    repo = Repository(engine)
    client = SourceClient(
        default_registry(), ProviderStateStore(repo), transport, environ, settings.sources
    )
    return SourcesService(repo, settings.sources, client)


def body_of(call: Call) -> dict[str, Any]:
    assert call.body is not None
    return json.loads(call.body)


def google(
    estimate: int = 2 * GiB,
    *,
    rows: list[list[object]] | None = None,
    total_rows: int | None = None,
    complete: bool = True,
    page_token: str | None = None,
) -> FakeRestTransport:
    """Fake OAuth + BigQuery: dry runs answer ``estimate``; real runs answer ``rows``."""
    t = FakeRestTransport()
    t.routes["oauth2.googleapis.com/token"] = ok(
        {"access_token": TOKEN, "expires_in": 3599, "token_type": "Bearer"}
    )
    fields = [
        {"name": "token_address", "type": "STRING"},
        {"name": "value", "type": "STRING"},
        {"name": "block_number", "type": "INTEGER"},
        {"name": "block_timestamp", "type": "TIMESTAMP"},
    ]
    data = (
        rows
        if rows is not None
        else [
            [
                "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
                "1000000",
                "21000000",
                "1733011200000000",
            ],
            ["0xdac17f958d2ee523a2206206994597c13d831ec7", None, "21000001", "1733011212000000"],
        ]
    )
    result: dict[str, Any] = {
        "jobReference": {"jobId": "job_1", "location": "US"},
        "jobComplete": True,
        "schema": {"fields": fields},
        "rows": [{"f": [{"v": v} for v in r]} for r in data],
        "totalRows": str(total_rows if total_rows is not None else len(data)),
        "totalBytesProcessed": str(estimate),
        "totalBytesBilled": str(estimate),
        "cacheHit": False,
    }
    if page_token:
        result["pageToken"] = page_token

    def queries(call: Call) -> tuple[int, object]:
        b = body_of(call)
        if b["dryRun"]:
            return 200, {"totalBytesProcessed": str(estimate), "jobReference": {"jobId": "dry"}}
        if not complete:
            return 200, {"jobReference": {"jobId": "job_1", "location": "US"}, "jobComplete": False}
        return 200, result

    t.routes[QUERIES] = queries
    t.routes[QUERIES + "/job_1"] = ok(result)
    return t


def real_runs(t: FakeRestTransport) -> list[Call]:
    return [
        c
        for c in t.calls
        if c.host == "bigquery.googleapis.com" and c.body and not body_of(c)["dryRun"]
    ]


START = date(2024, 12, 1)
END = date(2024, 12, 7)


# ---------- credentials ----------


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        ("not json", "not JSON"),
        (json.dumps({"type": "authorized_user"}), "not a service account"),
        (json.dumps({"type": "service_account", "project_id": "Bad Id"}), "project_id"),
    ],
)
def test_bad_service_account_keys_are_rejected_without_echoing_them(
    raw: str, fragment: str
) -> None:
    with pytest.raises(SourceError) as err:
        bigquery.parse_service_account(raw)
    assert fragment in str(err.value)
    assert raw not in str(err.value)


def test_an_unreadable_private_key_is_rejected(sa_json: str) -> None:
    data = json.loads(sa_json)
    data["private_key"] = "-----BEGIN PRIVATE KEY-----\nnot-a-key\n-----END PRIVATE KEY-----\n"
    with pytest.raises(SourceError, match="private_key cannot be read"):
        bigquery.parse_service_account(json.dumps(data))


def test_the_assertion_is_an_rs256_jwt_google_can_verify(
    sa_json: str, private_key: rsa.RSAPrivateKey
) -> None:
    sa = bigquery.parse_service_account(sa_json)
    assert "PRIVATE" not in repr(sa)
    jwt = bigquery.signed_assertion(sa, now=1_800_000_000)
    head, claims, sig = jwt.split(".")

    def unb64(part: str) -> bytes:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))

    assert json.loads(unb64(head)) == {"alg": "RS256", "typ": "JWT"}
    c = json.loads(unb64(claims))
    assert c["iss"] == "bip-reader@bip-test-project.iam.gserviceaccount.com"
    assert c["aud"] == "https://oauth2.googleapis.com/token"
    assert c["scope"] == "https://www.googleapis.com/auth/bigquery"
    assert c["exp"] - c["iat"] == 3600
    private_key.public_key().verify(
        unb64(sig), f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()
    )


# ---------- template inputs ----------


@pytest.mark.parametrize(
    ("template", "address", "start", "end", "fragment"),
    [
        ("drop_tables", WALLET, START, END, "unknown template"),
        ("eth_transactions", "0x1234", START, END, "40-hex"),
        ("eth_transactions", "0xzz" + "0" * 38, START, END, "40-hex"),
        ("eth_transactions", WALLET, END, START, "before start"),
        ("eth_transactions", WALLET, date(2024, 1, 1), date(2024, 3, 1), "limit is 31"),
        (
            "eth_transactions",
            WALLET,
            datetime.now(UTC).date(),
            datetime.now(UTC).date() + timedelta(days=2),
            "future",
        ),
    ],
)
def test_template_inputs_are_validated(
    template: str, address: str, start: date, end: date, fragment: str
) -> None:
    with pytest.raises(SourceError, match=fragment):
        bigquery.build(template, address, start, end, max_days=31, limit=10)


def test_inputs_are_bound_as_parameters_never_spliced_into_sql() -> None:
    spec = bigquery.build(
        "eth_token_transfers", WALLET.upper().replace("0X", "0x"), START, END, max_days=31, limit=5
    )
    body = bigquery._request_body(spec, dry_run=False, max_bytes=10 * GiB)  # pyright: ignore[reportPrivateUsage]
    assert WALLET not in body["query"]
    assert "@address" in body["query"]
    assert "LIMIT 5" in body["query"]
    params = {p["name"]: p["parameterValue"]["value"] for p in body["queryParameters"]}
    assert params == {
        "address": WALLET,
        "start": "2024-12-01 00:00:00 UTC",
        "end": "2024-12-08 00:00:00 UTC",  # end day is inclusive
    }
    assert body["maximumBytesBilled"] == str(10 * GiB)
    assert body["useLegacySql"] is False


# ---------- the query flow ----------


def test_a_query_dry_runs_then_runs_capped_and_stores_rows_with_provenance(
    engine: Engine, settings: Settings, sa_json: str
) -> None:
    t = google(estimate=2 * GiB)
    svc = make(engine, settings, t, {ENV: sa_json})
    out = svc.bigquery_query("eth_token_transfers", WALLET, START, END)

    hosts = [
        (c.host, body_of(c).get("dryRun") if c.host.startswith("bigquery") else None)
        for c in t.calls
    ]
    assert hosts == [
        ("oauth2.googleapis.com", None),
        ("bigquery.googleapis.com", True),
        ("bigquery.googleapis.com", False),
    ]
    token_call = t.calls[0]
    assert token_call.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert all(c.headers["Authorization"] == f"Bearer {TOKEN}" for c in t.calls[1:])
    assert body_of(t.calls[2])["maximumBytesBilled"] == str(
        settings.sources.bigquery_per_query_max_bytes
    )

    assert out["complete"] is True
    assert out["rows"][0] == {
        "token_address": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
        "value": "1000000",  # decimal strings stay strings
        "block_number": "21000000",
        "block_timestamp": "2024-12-01T00:00:00+00:00",
    }
    assert out["rows"][1]["value"] is None  # missing stays missing, never zero
    assert out["evidence_class"] == "verified_observation"
    assert out["basis"] == "provider_reported"

    usage = svc.bigquery_usage()
    assert usage["bytes_processed"] == 2 * GiB
    assert usage["queries"] == 1
    rec = svc.records(provider_id="bigquery")["items"][0]
    assert rec["kind"] == "eth_token_transfers"
    assert rec["subject"] == f"{WALLET}:2024-12-01:2024-12-07"
    assert rec["payload"]["job_id"] == "job_1"
    assert rec["request_id"]


def test_a_query_over_the_per_query_cap_is_refused_before_it_runs(
    engine: Engine, settings: Settings, sa_json: str
) -> None:
    t = google(estimate=11 * GiB)
    svc = make(engine, settings, t, {ENV: sa_json})
    with pytest.raises(SourceError, match="per-query limit") as err:
        svc.bigquery_query("eth_transactions", WALLET, START, END)
    assert err.value.code == "budget_exceeded"
    assert real_runs(t) == []
    assert svc.bigquery_usage()["bytes_processed"] == 0


def test_the_monthly_budget_survives_restarts_and_refuses_overruns(
    engine: Engine, settings: Settings, sa_json: str
) -> None:
    with Repository(engine).transaction() as conn:
        conn.execute(
            insert(schema.bigquery_usage).values(
                month=bigquery.month_key(),
                bytes_processed=511 * GiB,
                queries=40,
                updated_at=datetime.now(UTC),
            )
        )
    t = google(estimate=2 * GiB)
    svc = make(engine, settings, t, {ENV: sa_json})  # a fresh service: count comes from the DB
    est = svc.bigquery_estimate("eth_transactions", WALLET, START, END)
    assert est["allowed"] is False
    assert "1.0 GiB of this month's" in est["reason"]
    with pytest.raises(SourceError, match="budget"):
        svc.bigquery_query("eth_transactions", WALLET, START, END)
    assert real_runs(t) == []


def test_an_estimate_is_a_dry_run_only(engine: Engine, settings: Settings, sa_json: str) -> None:
    t = google(estimate=3 * GiB)
    svc = make(engine, settings, t, {ENV: sa_json})
    est = svc.bigquery_estimate("eth_transactions", WALLET, START, END)
    assert est == {
        "template": "eth_transactions",
        "subject": f"{WALLET}:2024-12-01:2024-12-07",
        "estimated_bytes": 3 * GiB,
        "allowed": True,
        "reason": None,
        "bytes_left": 512 * GiB,
    }
    assert real_runs(t) == []


def test_a_slow_job_is_polled_and_a_truncated_result_is_marked_incomplete(
    engine: Engine, settings: Settings, sa_json: str
) -> None:
    t = google(complete=False, total_rows=5000, page_token="next")
    svc = make(engine, settings, t, {ENV: sa_json})
    out = svc.bigquery_query("eth_token_transfers", WALLET, START, END)
    polls = [c for c in t.calls if c.path.endswith("/queries/job_1")]
    assert len(polls) == 1
    assert polls[0].query["location"] == "US"
    assert out["complete"] is False
    assert out["total_rows"] == 5000


def test_a_job_that_never_finishes_times_out_and_still_counts_its_estimate(
    engine: Engine, settings: Settings, sa_json: str
) -> None:
    t = google(complete=False)
    t.routes[QUERIES + "/job_1"] = ok({"jobReference": {"jobId": "job_1"}, "jobComplete": False})
    svc = make(engine, settings, t, {ENV: sa_json})
    with pytest.raises(SourceError) as err:
        svc.bigquery_query("eth_token_transfers", WALLET, START, END)
    assert err.value.code == "timeout"
    assert svc.bigquery_usage()["bytes_processed"] == 2 * GiB  # conservative


def test_the_access_token_is_reused_and_redacted(
    engine: Engine, settings: Settings, sa_json: str
) -> None:
    from bip.security.secrets import redact_text

    t = google()
    svc = make(engine, settings, t, {ENV: sa_json})
    svc.bigquery_query("eth_token_transfers", WALLET, START, END)
    svc.bigquery_query("eth_transactions", WALLET, START, END)
    assert sum(c.host == "oauth2.googleapis.com" for c in t.calls) == 1
    assert TOKEN not in redact_text(f"failed with {TOKEN}")


def test_the_key_can_come_from_a_file(
    engine: Engine, settings: Settings, sa_json: str, tmp_path: Path
) -> None:
    key_file = tmp_path / "sa.json"
    key_file.write_text(sa_json)
    svc = make(engine, settings, google(), {f"{ENV}_FILE": str(key_file)})
    assert svc.test("bigquery")["ok"] is True
    status = {s["provider_id"]: s for s in svc.status()["items"]}
    assert status["bigquery"]["key_set"] is True


def test_without_a_key_bigquery_says_how_to_configure_it(
    engine: Engine, settings: Settings
) -> None:
    svc = make(engine, settings, google(), {})
    res = svc.test("bigquery")
    assert res["ok"] is False
    assert res["code"] == "not_configured"


# ---------- API ----------


def test_api_usage_estimate_and_query(engine: Engine, settings: Settings, sa_json: str) -> None:
    t = google(estimate=GiB)
    app = create_app(
        settings,
        engine=engine,
        disk_guard=roomy_guard(settings.resolved_data_root),
        source_transport=t,
        environ={ENV: sa_json},
    )
    h = {"X-BIP-Client": "web"}
    q = "start=2024-12-01&end=2024-12-07"
    with TestClient(app) as c:
        assert c.get(f"{API}/sources/bigquery/usage").json()["bytes_left"] == 512 * GiB
        est = c.post(f"{API}/sources/bigquery/eth_transactions/{WALLET}/estimate?{q}", headers=h)
        assert est.status_code == 200
        assert est.json()["estimated_bytes"] == GiB
        res = c.post(f"{API}/sources/bigquery/eth_transactions/{WALLET}?{q}", headers=h)
        assert res.status_code == 200
        assert len(res.json()["rows"]) == 2
        bad = c.post(f"{API}/sources/bigquery/eth_transactions/0x12?{q}", headers=h)
        assert bad.status_code == 422
        assert c.post(f"{API}/sources/bigquery/test", headers=h).json()["ok"] is True
    assert required_role("POST", f"/sources/bigquery/eth_transactions/{WALLET}") == "admin"
    assert required_role("GET", "/sources/bigquery/usage") == "viewer"

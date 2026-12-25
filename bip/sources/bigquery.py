"""Google BigQuery public Ethereum dataset through fixed, read-only query templates.

The owner creates a Google Cloud project (the free BigQuery sandbox needs no billing account) and a
service account with the "BigQuery Job User" role, then pastes its JSON key on the Setup page as
``BIP_PROVIDER_GCP_SERVICE_ACCOUNT`` (or points ``BIP_PROVIDER_GCP_SERVICE_ACCOUNT_FILE`` at it).

Cost guards, in order (docs checked 2026-12-01: BigQuery ``jobs.query``, pricing, sandbox):

1. Only the templates in :data:`TEMPLATES` run. Inputs are bound as named query parameters, never
   spliced into SQL, and every template is bounded by a ``block_timestamp`` range of at most
   ``bigquery_max_days`` days, so BigQuery scans only those daily partitions.
2. A dry run (free) estimates the bytes first. Above ``bigquery_per_query_max_bytes``, or above
   what is left of ``bigquery_monthly_max_bytes`` this UTC month, the query is refused.
3. The real query carries ``maximumBytesBilled`` = the per-query cap, so BigQuery itself fails
   the job instead of scanning more than the cap if the estimate was wrong.
4. Bytes are counted in the database per UTC month (survives restarts).

Rows are kept as BigQuery returned them (decimal strings, ``None`` for missing values, never 0).
A truncated result is marked ``complete: false``.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from bip.sources.client import SourceClient, SourceError, SourceResponse, as_dict, as_list

PROVIDER = "bigquery"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an endpoint, not a secret
BASE = "https://bigquery.googleapis.com/bigquery/v2"
SCOPE = "https://www.googleapis.com/auth/bigquery"
LOCATION = "US"  # the bigquery-public-data crypto datasets live in the US multi-region
_JOB_TIMEOUT_MS = 15_000
_MAX_POLLS = 3
_ADDRESS = re.compile(r"^0x[0-9a-f]{40}$")

TemplateName = Literal["eth_token_transfers", "eth_transactions"]


@dataclass(frozen=True, slots=True)
class Template:
    name: str
    title: str
    dataset: str
    sql: str


TEMPLATES: dict[str, Template] = {
    "eth_token_transfers": Template(
        name="eth_token_transfers",
        title="ERC-20/721 transfers to or from an address",
        dataset="bigquery-public-data.crypto_ethereum.token_transfers",
        sql=(
            "SELECT token_address, from_address, to_address, value, transaction_hash, "
            "log_index, block_number, block_hash, block_timestamp "
            "FROM `bigquery-public-data.crypto_ethereum.token_transfers` "
            "WHERE block_timestamp >= @start AND block_timestamp < @end "
            "AND (from_address = @address OR to_address = @address) "
            "ORDER BY block_number, log_index LIMIT {limit}"
        ),
    ),
    "eth_transactions": Template(
        name="eth_transactions",
        title="Transactions sent or received by an address",
        dataset="bigquery-public-data.crypto_ethereum.transactions",
        sql=(
            "SELECT `hash`, nonce, from_address, to_address, value, receipt_status, "
            "block_number, block_hash, block_timestamp "
            "FROM `bigquery-public-data.crypto_ethereum.transactions` "
            "WHERE block_timestamp >= @start AND block_timestamp < @end "
            "AND (from_address = @address OR to_address = @address) "
            "ORDER BY block_number, transaction_index LIMIT {limit}"
        ),
    ),
}


# ---------------------------------------------------------------------------- credentials


@dataclass(frozen=True, slots=True)
class ServiceAccount:
    project_id: str
    client_email: str
    private_key: rsa.RSAPrivateKey

    def __repr__(self) -> str:  # never print the key
        return f"ServiceAccount(project_id={self.project_id!r}, client_email=...)"


def parse_service_account(raw: str) -> ServiceAccount:
    """A service-account key from its JSON. Errors never contain any part of the value."""
    try:
        data = json.loads(raw)
    except ValueError:
        raise SourceError("invalid_input", "the service account key is not JSON") from None
    body = as_dict(data)
    if body.get("type") != "service_account":
        raise SourceError("invalid_input", "the JSON is not a service account key")
    project = body.get("project_id")
    email = body.get("client_email")
    pem = body.get("private_key")
    if not isinstance(project, str) or not re.fullmatch(r"[a-z][a-z0-9\-]{4,61}[a-z0-9]", project):
        raise SourceError("invalid_input", "the key has no valid project_id")
    if not isinstance(email, str) or "@" not in email or len(email) > 200:
        raise SourceError("invalid_input", "the key has no valid client_email")
    if not isinstance(pem, str):
        raise SourceError("invalid_input", "the key has no private_key")
    try:
        key = serialization.load_pem_private_key(pem.encode(), password=None)
    except (ValueError, TypeError):
        raise SourceError("invalid_input", "the private_key cannot be read") from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise SourceError("invalid_input", "the private_key is not an RSA key")
    return ServiceAccount(project_id=project, client_email=email, private_key=key)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def signed_assertion(sa: ServiceAccount, now: int) -> str:
    """RS256 JWT for Google's OAuth 2.0 service-account flow (RFC 7523)."""
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iss": sa.client_email,
        "scope": SCOPE,
        "aud": TOKEN_URL,
        "iat": now,
        "exp": now + 3600,
    }
    signing_input = (
        _b64(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64(json.dumps(claims, separators=(",", ":")).encode())
    )
    signature = sa.private_key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
    return signing_input + "." + _b64(signature)


class TokenCache:
    """One access token per service account, reused until a minute before it expires."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._token: tuple[str, str, float] | None = None  # (client_email, token, expires_at)

    def get(self, client: SourceClient, sa: ServiceAccount) -> str:
        with self._lock:
            now = time.time()
            if self._token and self._token[0] == sa.client_email and self._token[2] - 60 > now:
                return self._token[1]
            assertion = signed_assertion(sa, int(now))
            resp = client.post_form(
                PROVIDER,
                TOKEN_URL,
                {
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
            )
            body = as_dict(resp.data)
            token = body.get("access_token")
            expires_in = body.get("expires_in")
            if not isinstance(token, str) or not token:
                raise SourceError("invalid_response", "Google returned no access token")
            client.register(token)
            ttl = float(expires_in) if isinstance(expires_in, int | float) else 3600.0
            self._token = (sa.client_email, token, now + ttl)
            return token


def load_account(client: SourceClient) -> ServiceAccount:
    return parse_service_account(client.require_key(PROVIDER))


# ---------------------------------------------------------------------------- queries


@dataclass(frozen=True, slots=True)
class QuerySpec:
    template: Template
    address: str
    start: date
    end: date  # inclusive day
    limit: int

    @property
    def subject(self) -> str:
        return f"{self.address}:{self.start.isoformat()}:{self.end.isoformat()}"


def build(
    template: str, address: str, start: date, end: date, *, max_days: int, limit: int
) -> QuerySpec:
    tpl = TEMPLATES.get(template)
    if tpl is None:
        raise SourceError("invalid_input", f"unknown template {template!r}")
    addr = address.strip().lower()
    if not _ADDRESS.fullmatch(addr):
        raise SourceError("invalid_input", "address must be a 0x-prefixed 40-hex Ethereum address")
    if end < start:
        raise SourceError("invalid_input", "end date is before start date")
    days = (end - start).days + 1
    if days > max_days:
        raise SourceError("invalid_input", f"date range is {days} days; the limit is {max_days}")
    if end > datetime.now(UTC).date():
        raise SourceError("invalid_input", "end date is in the future")
    return QuerySpec(tpl, addr, start, end, limit)


def _request_body(spec: QuerySpec, *, dry_run: bool, max_bytes: int) -> dict[str, Any]:
    start = datetime(spec.start.year, spec.start.month, spec.start.day, tzinfo=UTC)
    end = datetime(spec.end.year, spec.end.month, spec.end.day, tzinfo=UTC) + timedelta(days=1)

    def param(name: str, kind: str, value: str) -> dict[str, Any]:
        return {"name": name, "parameterType": {"type": kind}, "parameterValue": {"value": value}}

    body: dict[str, Any] = {
        "query": spec.template.sql.format(limit=int(spec.limit)),
        "useLegacySql": False,
        "parameterMode": "NAMED",
        "queryParameters": [
            param("address", "STRING", spec.address),
            param("start", "TIMESTAMP", start.strftime("%Y-%m-%d %H:%M:%S UTC")),
            param("end", "TIMESTAMP", end.strftime("%Y-%m-%d %H:%M:%S UTC")),
        ],
        "location": LOCATION,
        "dryRun": dry_run,
        "useQueryCache": True,
        "labels": {"client": "bip", "template": spec.template.name.replace("_", "-")},
    }
    if not dry_run:
        body["maximumBytesBilled"] = str(int(max_bytes))
        body["timeoutMs"] = _JOB_TIMEOUT_MS
        body["maxResults"] = int(spec.limit)
        body["formatOptions"] = {"useInt64Timestamp": True}
    return body


def _bytes(value: object) -> int | None:
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _error_message(body: dict[str, Any]) -> str | None:
    err = as_dict(body.get("error"))
    msg = err.get("message")
    return str(msg)[:200] if msg else None


def dry_run(client: SourceClient, token: str, sa: ServiceAccount, spec: QuerySpec) -> int:
    """Bytes BigQuery would process. Dry runs are free and use no quota."""
    resp = client.post_json(
        PROVIDER,
        f"{BASE}/projects/{sa.project_id}/queries",
        _request_body(spec, dry_run=True, max_bytes=0),
        headers={"Authorization": f"Bearer {token}"},
    )
    body = as_dict(resp.data)
    est = _bytes(body.get("totalBytesProcessed"))
    if est is None:
        raise SourceError(
            "invalid_response", _error_message(body) or "dry run returned no byte estimate"
        )
    return est


def _convert(field_type: str, value: object) -> object:
    if value is None:
        return None
    if field_type == "TIMESTAMP" and isinstance(value, str) and value.lstrip("-").isdigit():
        micros = int(value)
        return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=micros)).isoformat()
    return value  # INT64 / NUMERIC / STRING stay strings exactly as BigQuery sent them


def _rows(body: dict[str, Any]) -> tuple[list[str], list[dict[str, object]]]:
    fields = as_list(as_dict(body.get("schema")).get("fields")) or []
    names = [str(as_dict(f).get("name")) for f in fields]
    types = [str(as_dict(f).get("type")) for f in fields]
    out: list[dict[str, object]] = []
    for row in as_list(body.get("rows")) or []:
        cells = as_list(as_dict(row).get("f")) or []
        if len(cells) != len(names):
            raise SourceError("invalid_response", "a BigQuery row does not match its schema")
        out.append(
            {
                n: _convert(t, as_dict(c).get("v"))
                for n, t, c in zip(names, types, cells, strict=True)
            }
        )
    return names, out


def run(
    client: SourceClient, token: str, sa: ServiceAccount, spec: QuerySpec, *, max_bytes: int
) -> tuple[dict[str, Any], SourceResponse]:
    auth = {"Authorization": f"Bearer {token}"}
    resp = client.post_json(
        PROVIDER,
        f"{BASE}/projects/{sa.project_id}/queries",
        _request_body(spec, dry_run=False, max_bytes=max_bytes),
        headers=auth,
    )
    body = as_dict(resp.data)
    polls = 0
    while body.get("jobComplete") is not True:
        job_id = as_dict(body.get("jobReference")).get("jobId")
        if not isinstance(job_id, str) or polls >= _MAX_POLLS:
            raise SourceError("timeout", "BigQuery did not finish the query in time")
        polls += 1
        resp = client.get(
            PROVIDER,
            f"{BASE}/projects/{sa.project_id}/queries/{job_id}",
            params={
                "location": LOCATION,
                "timeoutMs": str(_JOB_TIMEOUT_MS),
                "maxResults": str(spec.limit),
                "formatOptions.useInt64Timestamp": "true",
            },
            headers=auth,
        )
        body = as_dict(resp.data)
    columns, rows = _rows(body)
    total = _bytes(body.get("totalRows"))
    processed = _bytes(body.get("totalBytesProcessed"))
    billed = _bytes(body.get("totalBytesBilled"))
    complete = body.get("pageToken") is None and (total is None or total <= len(rows))
    payload: dict[str, Any] = {
        "template": spec.template.name,
        "dataset": spec.template.dataset,
        "address": spec.address,
        "start": spec.start.isoformat(),
        "end": spec.end.isoformat(),
        "job_id": as_dict(body.get("jobReference")).get("jobId"),
        "cache_hit": body.get("cacheHit"),
        "bytes_processed": processed,
        "bytes_billed": billed,
        "total_rows": total,
        "complete": complete,
        "columns": columns,
        "rows": rows,
    }
    return payload, resp


def month_key(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y-%m")


def check_budget(
    estimate: int, used_this_month: int, *, per_query_max: int, monthly_max: int
) -> None:
    if estimate > per_query_max:
        raise SourceError(
            "budget_exceeded",
            f"this query would scan {human_bytes(estimate)}; "
            f"the per-query limit is {human_bytes(per_query_max)}",
        )
    if used_this_month + estimate > monthly_max:
        raise SourceError(
            "budget_exceeded",
            f"this query would scan {human_bytes(estimate)}; only "
            f"{human_bytes(max(monthly_max - used_this_month, 0))} of this month's "
            f"{human_bytes(monthly_max)} budget is left",
        )


def human_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{n} B"


def template_catalog() -> list[Mapping[str, str]]:
    return [{"name": t.name, "title": t.title, "dataset": t.dataset} for t in TEMPLATES.values()]

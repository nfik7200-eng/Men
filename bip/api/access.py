"""Who may call what. One table, fail-closed.

* Public: health, the login/status endpoints and the one-time first-administrator bootstrap
  (guarded by a code in an owner-only server file). Nothing else answers without a session.
* ``viewer``: every read.
* ``analyst``: changes to BIP's own analysis data (watchlists, cases, findings, labels, signals,
  alerts, discovery and AI research over stored data).
* ``admin``: anything that contacts a provider, changes provider state, trains a model, or manages
  users and the audit trail, **and any mutating route not listed below**. A route added later is
  therefore admin-only until someone decides otherwise.
"""

from __future__ import annotations

import re

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

PUBLIC_PATHS = frozenset({"/health", "/auth/login", "/auth/status", "/auth/bootstrap"})
"""Relative to the API prefix."""

SELF_SERVICE = frozenset({"/auth/logout", "/auth/password", "/auth/me"})
"""Any signed-in user, whatever the method."""

ADMIN_ANY = re.compile(r"^/(users|audit|setup)(/|$)")
"""Admin for every method. ``/setup`` reads too: they reveal which credentials are configured."""

ADMIN_WRITE = re.compile(r"^/alerts/channels/")
"""Mutating routes under an analyst prefix that contact an external service (Telegram test)."""

VIEWER_COMPUTE = tuple(
    re.compile(p)
    for p in (
        r"^/intel/forensics/rug-risk$",
        r"^/intel/forensics/clusters$",
        r"^/intel/investor/tokenomics$",
        r"^/intel/trader/position-size$",
        r"^/intel/trader/flow$",
    )
)
"""Stateless analytical POST routes over caller-supplied inputs (no state mutation)."""

ANALYST_WRITE = tuple(
    re.compile(p)
    for p in (
        r"^/intel/investor/theses(/|$)",
        r"^/intel/trader/setups(/|$)",
        r"^/watchlists(/|$)",
        r"^/investigations(/|$)",
        r"^/intelligence/analyze/",
        r"^/intelligence/findings/",
        r"^/intelligence/opportunities/",
        r"^/intelligence/watchlists/",
        r"^/ml/classify/",
        r"^/ml/labels(/|$)",
        r"^/ml/signal-ranking/evaluate$",
        r"^/research/",
        r"^/signals/",
        r"^/alerts/",
        r"^/alert-rules(/|$)",
        r"^/discovery/run$",
        r"^/discovery/expand/",
        r"^/entities/memory/refresh/",
        r"^/relationships/rebuild$",
        r"^/entities/labels(/|$)",
        r"^/cases(/|$)",
        r"^/curation/feedback$",
    )
)

ROLE_RANK = {"viewer": 0, "analyst": 1, "admin": 2}


def required_role(method: str, path: str) -> str | None:
    """Role needed for ``method`` on ``path`` (relative to the API prefix); ``None`` if public."""
    if path in PUBLIC_PATHS:
        return None
    if path in SELF_SERVICE:
        return "viewer"
    if ADMIN_ANY.match(path):
        return "admin"
    if method.upper() in SAFE_METHODS:
        return "viewer"
    if ADMIN_WRITE.match(path):
        return "admin"
    if method.upper() == "POST" and any(p.match(path) for p in VIEWER_COMPUTE):
        return "viewer"
    if any(p.match(path) for p in ANALYST_WRITE):
        return "analyst"
    return "admin"


def allows(role: str, needed: str) -> bool:
    return ROLE_RANK.get(role, -1) >= ROLE_RANK[needed]

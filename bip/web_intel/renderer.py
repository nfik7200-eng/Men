"""Optional Playwright browser-rendering engine for JS-heavy public pages.

Strictly opt-in (BIP_WEB_INTEL__PLAYWRIGHT_ENABLED=true and source render_mode="playwright").
Degrades gracefully with an explicit fallback reason when disabled or not installed, and NEVER
attempts to bypass CAPTCHAs, authentication, or access controls.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass


@dataclass(slots=True)
class RenderResult:
    ok: bool
    html: str = ""
    http_status: int | None = None
    content_type: str | None = None
    final_url: str | None = None
    fallback_reason: str | None = None


def is_playwright_installed() -> bool:
    try:
        importlib.import_module("playwright.sync_api")
    except Exception:
        return False
    return True


def render_with_playwright(
    url: str,
    *,
    playwright_enabled: bool,
    user_agent: str,
    timeout_s: float = 15.0,
) -> RenderResult:
    """Render a JS-heavy page with Playwright if enabled & installed; otherwise signal fallback."""
    if not playwright_enabled:
        return RenderResult(ok=False, fallback_reason="playwright_disabled")
    try:
        pw_mod = importlib.import_module("playwright.sync_api")
    except Exception:
        return RenderResult(ok=False, fallback_reason="playwright_not_installed")

    try:
        with pw_mod.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(user_agent=user_agent)
                page = context.new_page()
                resp = page.goto(url, wait_until="networkidle", timeout=int(timeout_s * 1000))
                html = page.content()
                status = resp.status if resp is not None else 200
                ctype = resp.headers.get("content-type") if resp is not None else "text/html"
                final_url = page.url
                return RenderResult(
                    ok=True,
                    html=html,
                    http_status=status,
                    content_type=ctype,
                    final_url=final_url,
                )
            finally:
                browser.close()
    except Exception as exc:
        return RenderResult(ok=False, fallback_reason=f"playwright_error:{type(exc).__name__}")

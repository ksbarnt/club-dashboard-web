"""Shared HTTP plumbing for talking to events.vex.com via pyvexevents."""

from __future__ import annotations

import logging
import random
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional
from urllib.parse import urlsplit

import requests
from pyvexevents import VexEventsClient

logger = logging.getLogger(__name__)

MAX_RETRIES = 5  # retries of a 429, on top of the first attempt
BACKOFF_BASE = 5  # seconds; waits are 5, 25, 125, 625, 625
MAX_BACKOFF = 625
MAX_RETRY_AFTER = 3125  # asked by Retry-After to wait longer, we give up

_RATE_LIMIT_HEADERS = (
    "Retry-After",
    "X-RateLimit-Limit",
    "X-RateLimit-Remaining",
    "X-RateLimit-Reset",
    "RateLimit",
    "RateLimit-Policy",
    "RateLimit-Limit",
    "RateLimit-Remaining",
    "RateLimit-Reset",
)


def _retry_after(response: requests.Response) -> Optional[float]:
    """Seconds Retry-After asks for (given as seconds or an HTTP date), or
    None if it's absent, unreadable, or not in the future -- a 0 would have
    us hammering a server that just rate limited us."""
    value = (response.headers.get("Retry-After") or "").strip()
    if not value:
        return None
    if value.isdigit():
        seconds = float(value)
    else:
        try:
            until = parsedate_to_datetime(value)
            seconds = (until - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError):
            return None
    return seconds if seconds > 0 else None


class _LoggingSession(requests.Session):
    """Logs every outgoing request and the status it got back, and retries
    429 (rate limited) responses. Request headers are deliberately never
    logged -- they carry the API token."""

    def send(self, request: requests.PreparedRequest, **kwargs) -> requests.Response:
        url = urlsplit(request.url)
        body = request.body
        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="replace")
        summary = f"{request.method} path={url.path} query={url.query or '-'} body={body or '-'}"

        retry = 0
        while True:
            note = f" (retry {retry}/{MAX_RETRIES})" if retry else ""
            logger.info("VEX request%s: %s", note, summary)
            try:
                response = super().send(request, **kwargs)
            except requests.RequestException as exc:
                # No HTTP status to report: the request never got a response.
                logger.warning("VEX no response%s: %s error=%s", note, summary, type(exc).__name__)
                raise

            if response.status_code != 429:
                logger.info("VEX response%s: %s status=%s", note, summary, response.status_code)
                return response

            limits = " ".join(
                f"{name}={response.headers[name]!r}"
                for name in _RATE_LIMIT_HEADERS
                if name in response.headers
            )
            asked = _retry_after(response)
            # Jitter keeps parallel workers from all coming back at once.
            delay = asked if asked is not None else min(BACKOFF_BASE ** (retry + 1), MAX_BACKOFF) + random.random()
            if retry >= MAX_RETRIES:
                action = "giving up: no retries left"
            elif asked is not None and asked > MAX_RETRY_AFTER:
                action = f"giving up: asked to wait {delay:.0f}s"
            else:
                action = f"retrying in {delay:.1f}s"
            logger.warning(
                "VEX response%s: %s status=429 %s; %s",
                note,
                summary,
                limits or "(no rate-limit headers)",
                action,
            )
            if not action.startswith("retrying"):
                return response
            response.close()
            time.sleep(delay)
            retry += 1


# Reused across every request for connection pooling. Never closed until
# process exit, which is fine for a long-lived desktop app.
_SHARED_SESSION = _LoggingSession()


def client_for(token: Optional[str]) -> VexEventsClient:
    """Build a client that borrows (does not own/close) the shared session.

    ``token`` may be ``None`` for the world-skills endpoint, the only
    unauthenticated call in the API.
    """
    return VexEventsClient(token=token, session=_SHARED_SESSION)

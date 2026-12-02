"""Shared HTTP plumbing for talking to events.vex.com via pyvexevents."""

from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import urlsplit

import requests
from pyvexevents import VexEventsClient

logger = logging.getLogger(__name__)


class _LoggingSession(requests.Session):
    """Logs every outgoing request and the status it got back. Headers are
    deliberately never logged -- they carry the API token."""

    def send(self, request: requests.PreparedRequest, **kwargs) -> requests.Response:
        url = urlsplit(request.url)
        body = request.body
        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="replace")
        summary = f"{request.method} path={url.path} query={url.query or '-'} body={body or '-'}"
        logger.info("VEX request: %s", summary)
        try:
            response = super().send(request, **kwargs)
        except requests.RequestException as exc:
            # No HTTP status to report: the request never got a response.
            logger.warning("VEX no response: %s error=%s", summary, type(exc).__name__)
            raise
        logger.info("VEX response: %s status=%s", summary, response.status_code)
        return response


# Reused across every request for connection pooling. Never closed until
# process exit, which is fine for a long-lived desktop app.
_SHARED_SESSION = _LoggingSession()


def client_for(token: Optional[str]) -> VexEventsClient:
    """Build a client that borrows (does not own/close) the shared session.

    ``token`` may be ``None`` for the world-skills endpoint, the only
    unauthenticated call in the API.
    """
    return VexEventsClient(token=token, session=_SHARED_SESSION)

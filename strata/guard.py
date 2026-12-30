"""Protections around the web app: headers, limits, and keys only over safe connections."""

from __future__ import annotations

import threading
import time
from collections import deque

from fastapi import HTTPException, Request

LOCAL = {"localhost", "127.0.0.1", "::1"}
HEADERS = {
    # Only this site's own files may run, load, or receive data. No other site may frame it.
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self'; font-src 'self'; connect-src 'self'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


class Limit:
    """At most `most` events per visitor in `seconds`. Kept in memory, so per process."""

    def __init__(self, most: int, seconds: float):
        self.most, self.seconds = most, seconds
        self.events: dict[str, deque[float]] = {}
        self.lock = threading.Lock()  # requests run in several threads

    def reached(self, who: str) -> bool:
        now = time.monotonic()
        with self.lock:
            events = self.events.get(who, deque())
            while events and now - events[0] > self.seconds:
                events.popleft()
            if not events:
                self.events.pop(who, None)  # forget quiet visitors
            return len(events) >= self.most

    def add(self, who: str) -> None:
        with self.lock:
            self.events.setdefault(who, deque()).append(time.monotonic())


def visitor(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def require_safe_connection(request: Request) -> None:
    """A key or a policy sent over plain HTTP could be read by anyone on the way."""
    if request.url.scheme != "https" and request.url.hostname not in LOCAL:
        raise HTTPException(403, "use HTTPS: keys and policies are not accepted over plain HTTP")

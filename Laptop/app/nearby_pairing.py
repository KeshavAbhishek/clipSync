from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass


@dataclass
class JoinRequest:
    key: str
    code: str
    address: str
    expires_at: float
    approved: bool = False


class NearbyPairing:
    """Hold one short-lived request until a user approves it on the PC."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._request: JoinRequest | None = None

    def _current(self) -> JoinRequest | None:
        if self._request and self._request.expires_at <= time.monotonic():
            self._request = None
        return self._request

    def start(self, address: str) -> JoinRequest | None:
        with self._lock:
            if self._current():
                return None
            self._request = JoinRequest(
                key=secrets.token_urlsafe(24),
                code=f"{secrets.randbelow(1000000):06d}",
                address=address,
                expires_at=time.monotonic() + 60,
            )
            return self._request

    def pending(self) -> JoinRequest | None:
        with self._lock:
            request = self._current()
            return request if request and not request.approved else None

    def decide(self, request: JoinRequest, approved: bool) -> None:
        with self._lock:
            if self._current() is request:
                request.approved = approved
                if not approved:
                    self._request = None

    def claim(self, key: str, address: str) -> bool | None:
        with self._lock:
            request = self._current()
            if not request or request.address != address or not secrets.compare_digest(request.key, key):
                return None
            if not request.approved:
                return False
            self._request = None
            return True

    def clear(self) -> None:
        with self._lock:
            self._request = None

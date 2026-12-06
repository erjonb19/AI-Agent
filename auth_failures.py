"""Failed API-key attempts: counted, audited and throttled per client (backlog item 35).

Every refused key (missing or wrong) on the API and on MCP over HTTP is
recorded here:

* AUDITED -- an `auth_failure` line on the `governed.auth` logger and, when the
  API's audit logger is attached, in the audit JSONL: client address, path,
  how many failures that client has in the window. Never the key, not even a
  prefix: a near-miss key is still a secret.
* COUNTED -- per client address, over `AUTH_FAILURE_WINDOW_SEC` (default 300).
* THROTTLED, only with `AUTH_FAILURE_LOCKOUT=1` -- past
  `AUTH_FAILURES_PER_WINDOW` (default 10) failures in the window, every request
  from that client gets 429 + Retry-After until the window ends.

Lockout is OFF by default. On Render the server sees the platform proxy's
address, not the caller's, until uvicorn trusts the forwarded header (backlog
item 38), so every caller shares one address: a lockout would let one scanner
lock everyone out, and a 429 for wrong keys only would not slow guessing (a
correct key still answers 200). So by default this is audit and counting:
`failures_in_window` and `throttled` in each audit event show a brute-force
attempt. Turn the lockout on where the client address is real.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Optional

from settings import Settings

log = logging.getLogger("governed.auth")


class AuthFailures:
    """Per-client failure counts over a fixed window. Thread-safe; bounded."""

    MAX_CLIENTS = 10_000

    def __init__(
        self,
        per_window: Optional[int] = None,
        window_sec: Optional[int] = None,
        lockout: Optional[bool] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        s = Settings.from_env()  # read when the throttle is made, as before (item 18 step 1g)
        self.per_window = per_window if per_window is not None else s.auth_failures_per_window
        self.window_sec = window_sec if window_sec is not None else s.auth_failure_window_sec
        if lockout is None:
            lockout = s.auth_failure_lockout
        self.lockout = lockout
        self.clock = clock
        self._lock = threading.Lock()
        self._counts: dict[str, tuple[float, int]] = {}
        self.audit: Optional[Any] = None  # an AuditLogger, attached by the host app
        self.total = 0

    def _current(self, client: str, now: float) -> tuple[float, int]:
        start, n = self._counts.get(client, (now, 0))
        if now - start >= self.window_sec:
            return now, 0
        return start, n

    def throttled(self, client: str) -> bool:
        """True when `client` is over the limit in the current window."""
        with self._lock:
            return self._current(client, self.clock())[1] >= self.per_window

    def retry_after(self, client: str) -> int:
        with self._lock:
            now = self.clock()
            start, _ = self._current(client, now)
            return max(1, int(self.window_sec - (now - start)) + 1)

    def record(self, client: str, path: str, surface: str) -> int:
        """Count one refused key and audit it. Returns the client's count."""
        with self._lock:
            now = self.clock()
            start, n = self._current(client, now)
            n += 1
            self._counts[client] = (start, n)
            self.total += 1
            if len(self._counts) > self.MAX_CLIENTS:  # forget the oldest half
                for k in sorted(self._counts, key=lambda k: self._counts[k][0])[
                    : self.MAX_CLIENTS // 2
                ]:
                    del self._counts[k]
        throttled = n > self.per_window
        log.warning(
            "auth_failure surface=%s client=%s path=%s failures_in_window=%d%s",
            surface,
            client,
            path,
            n,
            " throttled" if throttled else "",
        )
        audit = self.audit
        if audit is not None:
            try:
                audit.log_auth_failure(
                    client=client,
                    path=path,
                    surface=surface,
                    failures_in_window=n,
                    throttled=throttled,
                )
            except Exception as e:  # noqa: BLE001 -- auditing must never break a refusal
                from src.runtime.audit_logger import record_failure

                record_failure("auth_failure", e)  # the type only, no traceback (item 63)
        return n

    def summary(self) -> dict:
        """Counts only, never client addresses (backlog item 59: /metrics and
        the nightly security alert read this)."""
        with self._lock:
            now = self.clock()
            over = sum(1 for c in self._counts if self._current(c, now)[1] >= self.per_window)
            return {
                "total": self.total,
                "clients_over_limit": over,
                "per_window": self.per_window,
                "window_sec": self.window_sec,
                "lockout": self.lockout,
            }

    def reset(self) -> None:
        with self._lock:
            self._counts.clear()
            self.total = 0


FAILURES = AuthFailures()

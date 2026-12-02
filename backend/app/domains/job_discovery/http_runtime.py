"""Process-local provider rate limiting, retries, and circuit breaking.

State is intentionally process-local for Stage 2. Multiple workers do not
share token buckets or circuit state; a distributed limiter requires a
separate approved store.
"""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.domains.job_discovery.http_safety import Deadline


class ProviderRuntimeError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ProviderRateLimitError(ProviderRuntimeError):
    def __init__(self):
        super().__init__("provider_rate_limited")


class ProviderCircuitOpenError(ProviderRuntimeError):
    def __init__(self):
        super().__init__("provider_circuit_open")


@dataclass(frozen=True)
class ProviderRuntimePolicy:
    requests_per_second: float = 1.0
    burst: int = 1
    max_retries: int = 2
    backoff_base_seconds: float = 0.5
    backoff_max_seconds: float = 5.0
    circuit_failure_threshold: int = 5
    circuit_reset_seconds: float = 60.0


class ProviderRuntime:
    def __init__(self, policy: ProviderRuntimePolicy):
        self._policy = policy
        self._lock = threading.Lock()
        self._tokens = float(max(1, policy.burst))
        self._last_refill = time.monotonic()
        self._failures = 0
        self._open_until = 0.0

    def _refill_locked(self, now: float) -> None:
        elapsed = max(0.0, now - self._last_refill)
        self._tokens = min(
            float(max(1, self._policy.burst)),
            self._tokens + elapsed * self._policy.requests_per_second,
        )
        self._last_refill = now

    def before_request(self, deadline: "Deadline | None" = None) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                if self._open_until > now:
                    raise ProviderCircuitOpenError()
                self._refill_locked(now)
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait = (1.0 - self._tokens) / max(
                    self._policy.requests_per_second, 0.001
                )
            if deadline is not None and wait >= deadline.remaining():
                raise ProviderRateLimitError()
            time.sleep(min(wait, 0.1))

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._open_until = 0.0

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= max(
                1, self._policy.circuit_failure_threshold
            ):
                self._open_until = (
                    time.monotonic() + self._policy.circuit_reset_seconds
                )

    def retry_delay(
        self,
        attempt: int,
        *,
        retry_after_seconds: float | None = None,
        deadline: "Deadline | None" = None,
    ) -> float | None:
        if attempt >= max(0, self._policy.max_retries):
            return None
        delay = min(
            self._policy.backoff_max_seconds,
            self._policy.backoff_base_seconds * (2 ** attempt),
        )
        if retry_after_seconds is not None:
            delay = max(delay, retry_after_seconds)
        if deadline is not None and delay >= deadline.remaining():
            return None
        return max(0.0, delay)


_RUNTIMES: dict[str, ProviderRuntime] = {}
_RUNTIME_LOCK = threading.Lock()


def get_provider_runtime(
    provider: str, policy: ProviderRuntimePolicy
) -> ProviderRuntime:
    key = provider.strip().lower()
    with _RUNTIME_LOCK:
        runtime = _RUNTIMES.get(key)
        if runtime is None:
            runtime = ProviderRuntime(policy)
            _RUNTIMES[key] = runtime
        return runtime


def clear_provider_runtimes() -> None:
    with _RUNTIME_LOCK:
        _RUNTIMES.clear()

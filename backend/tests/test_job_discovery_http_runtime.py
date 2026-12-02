"""Offline tests for provider runtime controls and error redaction."""

from __future__ import annotations

import time

import pytest

from app.domains.job_discovery.http_errors import redact_error_message
from app.domains.job_discovery.http_runtime import (
    ProviderCircuitOpenError,
    ProviderRateLimitError,
    ProviderRuntime,
    ProviderRuntimePolicy,
    clear_provider_runtimes,
    get_provider_runtime,
)
from app.domains.job_discovery.http_safety import (
    Deadline,
    SafeHttpFetchError,
    _is_retryable,
    _retry_after_seconds,
)
from tests.budget_test_helpers import bind_budget


def test_rate_limit_fails_when_deadline_cannot_wait():
    runtime = ProviderRuntime(
        ProviderRuntimePolicy(requests_per_second=1, burst=1)
    )
    runtime.before_request(Deadline(1))
    with pytest.raises(ProviderRateLimitError):
        runtime.before_request(Deadline(0.01))


def test_circuit_opens_and_allows_probe_after_reset():
    runtime = ProviderRuntime(
        ProviderRuntimePolicy(
            requests_per_second=100,
            burst=100,
            circuit_failure_threshold=2,
            circuit_reset_seconds=0.01,
        )
    )
    runtime.record_failure()
    runtime.record_failure()
    with pytest.raises(ProviderCircuitOpenError):
        runtime.before_request(Deadline(1))
    time.sleep(0.02)
    runtime.before_request(Deadline(1))
    runtime.record_success()


def test_retry_delay_is_bounded_and_deadline_aware():
    runtime = ProviderRuntime(
        ProviderRuntimePolicy(
            requests_per_second=100,
            burst=100,
            max_retries=2,
            backoff_base_seconds=0.1,
            backoff_max_seconds=1,
        )
    )
    assert runtime.retry_delay(0) == pytest.approx(0.1)
    assert runtime.retry_delay(1) == pytest.approx(0.2)
    assert runtime.retry_delay(2) is None
    assert runtime.retry_delay(0, deadline=Deadline(0.05)) is None
    assert runtime.retry_delay(0, retry_after_seconds=2) == 2


def test_provider_runtime_registry_is_reusable_and_clearable():
    policy = ProviderRuntimePolicy()
    first = get_provider_runtime("greenhouse", policy)
    second = get_provider_runtime("greenhouse", policy)
    assert first is second
    clear_provider_runtimes()
    third = get_provider_runtime("greenhouse", policy)
    assert third is not first


def test_retry_after_numeric_and_invalid_values():
    assert _retry_after_seconds(((b"retry-after", b"2"),)) == 2
    assert _retry_after_seconds(((b"retry-after", b"not-a-date"),)) is None
    assert _retry_after_seconds(((b"retry-after", b"-1"),)) is None


def test_retryable_error_taxonomy():
    assert _is_retryable(SafeHttpFetchError("http_error", status=503))
    assert _is_retryable(SafeHttpFetchError("http_error", status=429))
    assert not _is_retryable(SafeHttpFetchError("http_error", status=404))
    assert not _is_retryable(
        SafeHttpFetchError("unsupported_content_type")
    )


def test_error_redaction_removes_sensitive_values():
    message = (
        "failed https://api.example.com/jobs?token=abc123 "
        "user@example.com Bearer abcdefghijklmnop "
        "10.0.0.5 2001:db8::1"
    )
    redacted = redact_error_message(message)
    assert redacted is not None
    assert "https://" not in redacted
    assert "abc123" not in redacted
    assert "user@example.com" not in redacted
    assert "abcdefghijklmnop" not in redacted
    assert "10.0.0.5" not in redacted
    assert "2001:db8" not in redacted
    assert "[url]" in redacted
    assert "[email]" in redacted
    assert "[ip]" in redacted


def test_safe_client_retries_transient_provider_errors(monkeypatch):
    from app.domains.job_discovery.http_safety import (
        FetchedResponse,
        FetchPolicyAuthority,
        SafeHttpClient,
    )

    runtime = ProviderRuntime(
        ProviderRuntimePolicy(
            requests_per_second=100,
            burst=100,
            max_retries=1,
            backoff_base_seconds=0,
            backoff_max_seconds=0,
        )
    )
    authority = FetchPolicyAuthority()
    client = SafeHttpClient(
        resolver=lambda _host: ["8.8.8.8"]
    )
    bind_budget(client, source_id="test-source", seconds=2.0)
    calls = {"count": 0}

    def fake_pinned(
        self, url, *, policy, content_types, accept
    ):
        calls["count"] += 1
        if calls["count"] == 1:
            raise SafeHttpFetchError(
                "http_error", status=429, retry_after_seconds=0.01
            )
        return FetchedResponse(
            body=b'{"ok": true}',
            status=200,
            headers=((b"content-type", b"application/json"),),
        )

    monkeypatch.setattr(
        SafeHttpClient, "_fetch_bytes_pinned", fake_pinned
    )
    policy = authority.issue(
        source_id="test-source",
        provider="custom",
        base_url="https://api.example.com",
        runtime=runtime,
    )
    payload, status = client.fetch_json(
        "https://api.example.com/data",
        policy=policy,
        source_id="test-source",
    )
    assert payload == {"ok": True}
    assert status == 200
    assert calls["count"] == 2

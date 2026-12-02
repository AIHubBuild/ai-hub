"""Adversarial per-hop provider rate-limit tests for H-02.

All tests are offline: a scripted client replaces only the pinned send
step, while the real policy validation, per-hop token acquisition, and
DNS/public-IP pinning run. No sockets, DNS, or provider endpoints are
contacted.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import time
from urllib.parse import urlsplit

import httpcore
import pytest

from app.domains.job_discovery import http_safety
from app.domains.job_discovery.http_runtime import (
    ProviderRateLimitError,
    ProviderRuntime,
    ProviderRuntimePolicy,
)
from app.domains.job_discovery.http_safety import (
    Deadline,
    FetchPolicyAuthority,
    FetchedResponse,
    PinnedTarget,
    SafeHttpClient,
    SafeHttpFetchError,
    UnsafeUrlError,
    _RedirectRequired,
)
from tests.budget_test_helpers import bind_budget


def _ok() -> FetchedResponse:
    return FetchedResponse(
        body=b'{"ok": true}',
        status=200,
        headers=((b"content-type", b"application/json"),),
    )


class _ScriptedClient(SafeHttpClient):
    """Offline client: real validate/token/DNS, scripted HTTP responses."""

    def __init__(self, script, **kwargs):
        super().__init__(**kwargs)
        self._script = list(script)
        self.hops: list[str] = []

    def _transmit_pinned_request(
        self, target, *, deadline, policy, content_types, accept
    ):
        self.hops.append(target.url)
        runtime = policy.runtime
        if runtime is not None and hasattr(runtime, "before_calls"):
            assert runtime.before_calls == len(self.hops)
        if deadline.expired():
            raise SafeHttpFetchError("request_timeout")
        action = self._script.pop(0) if self._script else ("ok",)
        kind = action[0]
        if kind == "redirect":
            raise _RedirectRequired(
                action[1], action[2], base_url=target.url
            )
        if kind == "error":
            raise SafeHttpFetchError(action[1])
        if kind == "http_error":
            raise SafeHttpFetchError("http_error", status=action[1])
        if kind == "slow_redirect":
            time.sleep(action[1])
            raise _RedirectRequired(
                action[2], action[3], base_url=target.url
            )
        return _ok()


class _SlowOkClient(SafeHttpClient):
    def __init__(self, delay: float = 0.05, **kwargs):
        super().__init__(**kwargs)
        self._delay = delay

    def _transmit_pinned_request(
        self, target, *, deadline, policy, content_types, accept
    ):
        time.sleep(self._delay)
        return _ok()


class _CountingRuntime(ProviderRuntime):
    def __init__(self, policy=None, *, fail_after=None):
        super().__init__(
            policy
            or ProviderRuntimePolicy(
                requests_per_second=100,
                burst=100,
                max_retries=0,
            )
        )
        self.before_calls = 0
        self.success_calls = 0
        self.failure_calls = 0
        self._fail_after = fail_after

    def before_request(self, deadline=None):
        self.before_calls += 1
        if (
            self._fail_after is not None
            and self.before_calls > self._fail_after
        ):
            raise ProviderRateLimitError()
        return super().before_request(deadline)

    def record_success(self):
        self.success_calls += 1
        return super().record_success()

    def record_failure(self):
        self.failure_calls += 1
        return super().record_failure()


@pytest.fixture
def authority():
    auth = FetchPolicyAuthority()
    yield auth
    auth.revoke_all()


def _issue(
    authority,
    runtime,
    *,
    provider="custom",
    base_url="https://api.example.com",
    max_redirects=3,
):
    return authority.issue(
        source_id="source-a",
        provider=provider,
        base_url=base_url,
        runtime=runtime,
        max_redirects=max_redirects,
    )


def _client(script, *, resolver=None, seconds=60.0):
    client = _ScriptedClient(
        script, resolver=resolver or (lambda _host: ["8.8.8.8"])
    )
    bind_budget(client, source_id="source-a", seconds=seconds)
    return client


def test_same_host_redirects_consume_one_token_per_hop(authority):
    runtime = _CountingRuntime()
    policy = _issue(authority, runtime)
    client = _client(
        [
            ("redirect", "/p1", 302),
            ("redirect", "/p2", 302),
            ("redirect", "/p3", 302),
            ("ok",),
        ]
    )

    _, status = client.fetch_json(
        "https://api.example.com/jobs",
        policy=policy,
        source_id="source-a",
    )

    assert status == 200
    assert len(client.hops) == 4
    assert runtime.before_calls == 4
    assert runtime.success_calls == 1


def test_cross_host_redirects_within_provider_consume_one_token_per_hop(
    authority,
):
    runtime = _CountingRuntime()
    policy = _issue(
        authority, runtime, provider="lever", base_url=None
    )
    client = _client(
        [
            ("redirect", "https://api.eu.lever.co/data", 302),
            ("ok",),
        ]
    )

    client.fetch_json(
        "https://api.lever.co/jobs",
        policy=policy,
        source_id="source-a",
    )

    hosts = [urlsplit(hop).hostname for hop in client.hops]
    assert hosts == ["api.lever.co", "api.eu.lever.co"]
    assert runtime.before_calls == 2


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_each_redirect_status_consumes_a_token(authority, status):
    runtime = _CountingRuntime()
    policy = _issue(authority, runtime)
    client = _client([("redirect", "/next", status), ("ok",)])

    client.fetch_json(
        "https://api.example.com/jobs",
        policy=policy,
        source_id="source-a",
    )

    assert len(client.hops) == 2
    assert runtime.before_calls == 2


def test_redirect_loop_is_bounded_and_metered(authority):
    runtime = _CountingRuntime()
    policy = _issue(authority, runtime, max_redirects=3)
    client = _client([("redirect", "/loop", 302)] * 8)

    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/jobs",
            policy=policy,
            source_id="source-a",
        )

    assert caught.value.code == "too_many_redirects"
    assert len(client.hops) == 4
    assert runtime.before_calls == 4


def test_rate_limit_exhaustion_mid_chain_prevents_next_connection(
    authority,
):
    runtime = _CountingRuntime(fail_after=1)
    policy = _issue(authority, runtime)
    client = _client(
        [("redirect", "/p1", 302), ("redirect", "/p2", 302), ("ok",)]
    )

    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/jobs",
            policy=policy,
            source_id="source-a",
        )

    assert caught.value.code == "provider_rate_limited"
    assert len(client.hops) == 1
    assert runtime.before_calls == 2


def test_burst_one_allows_initial_connection_but_not_next_redirect(
    authority,
):
    runtime = ProviderRuntime(
        ProviderRuntimePolicy(requests_per_second=0.001, burst=1)
    )
    policy = _issue(authority, runtime)
    client = _client(
        [("redirect", "/p1", 302), ("ok",)], seconds=0.2
    )

    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/jobs",
            policy=policy,
            source_id="source-a",
        )

    assert caught.value.code == "provider_rate_limited"
    assert len(client.hops) == 1


def test_combined_retry_and_redirect_consume_tokens(authority):
    runtime = _CountingRuntime(
        ProviderRuntimePolicy(
            requests_per_second=100,
            burst=100,
            max_retries=1,
            backoff_base_seconds=0,
            backoff_max_seconds=0,
        )
    )
    policy = _issue(authority, runtime)
    client = _client(
        [
            ("redirect", "/a1", 302),
            ("error", "connection_failed"),
            ("redirect", "/b1", 302),
            ("ok",),
        ]
    )

    _, status = client.fetch_json(
        "https://api.example.com/jobs",
        policy=policy,
        source_id="source-a",
    )

    assert status == 200
    assert len(client.hops) == 4
    assert runtime.before_calls == 4
    assert runtime.failure_calls == 1
    assert runtime.success_calls == 1


def test_deadline_expiry_mid_chain_prevents_additional_connections(
    authority,
):
    runtime = _CountingRuntime()
    policy = _issue(authority, runtime)
    client = _client(
        [("slow_redirect", 0.15, "/next", 302), ("ok",)],
        seconds=0.05,
    )

    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/jobs",
            policy=policy,
            source_id="source-a",
        )

    assert caught.value.code == "request_timeout"
    assert len(client.hops) == 1
    assert runtime.before_calls == 1


def test_host_casing_443_and_scheme_relative_redirects_use_same_bucket(
    authority,
):
    runtime = _CountingRuntime()
    policy = _issue(authority, runtime)
    client = _client(
        [
            ("redirect", "HTTPS://API.EXAMPLE.COM:443/p1", 302),
            ("redirect", "//api.example.com/p2", 302),
            ("redirect", "/p3", 302),
            ("ok",),
        ]
    )

    client.fetch_json(
        "https://api.example.com/jobs",
        policy=policy,
        source_id="source-a",
    )

    assert len(client.hops) == 4
    assert runtime.before_calls == 4
    assert {urlsplit(hop).hostname for hop in client.hops} == {
        "api.example.com"
    }


def test_non_443_target_is_rejected_before_connection(authority):
    runtime = _CountingRuntime()
    policy = _issue(authority, runtime)
    client = _client(
        [("redirect", "https://api.example.com:8443/x", 302), ("ok",)]
    )

    with pytest.raises(UnsafeUrlError) as caught:
        client.fetch_json(
            "https://api.example.com/jobs",
            policy=policy,
            source_id="source-a",
        )

    assert caught.value.code == "unsupported_port"
    assert len(client.hops) == 1
    assert runtime.before_calls == 1


@pytest.mark.parametrize(
    "location,provider,base_url,expected",
    [
        (
            "https://127.0.0.1/secret",
            "custom",
            "https://api.example.com",
            "unsafe_ip",
        ),
        (
            "https://evil.example/secret",
            "custom",
            "https://api.example.com",
            "host_not_allowed",
        ),
        (
            "https://api.lever.co/jobs",
            "greenhouse",
            None,
            "host_not_allowed",
        ),
    ],
)
def test_unsafe_redirect_targets_rejected_before_connection(
    authority, location, provider, base_url, expected
):
    runtime = _CountingRuntime()
    policy = _issue(
        authority, runtime, provider=provider, base_url=base_url
    )
    start = (
        "https://boards-api.greenhouse.io/jobs"
        if provider == "greenhouse"
        else "https://api.example.com/jobs"
    )
    client = _client([("redirect", location, 302), ("ok",)])

    with pytest.raises(UnsafeUrlError) as caught:
        client.fetch_json(start, policy=policy, source_id="source-a")

    assert caught.value.code == expected
    assert len(client.hops) == 1
    assert runtime.before_calls == 1


def test_concurrent_requests_share_runtime_without_exceeding_tokens(
    authority,
):
    runtime = _CountingRuntime(
        ProviderRuntimePolicy(
            requests_per_second=0.0001, burst=2, max_retries=0
        )
    )
    policy = _issue(authority, runtime)
    client = _SlowOkClient(resolver=lambda _host: ["8.8.8.8"])
    bind_budget(client, source_id="source-a", seconds=0.5)

    def run(_index):
        try:
            client.fetch_json(
                "https://api.example.com/jobs",
                policy=policy,
                source_id="source-a",
            )
            return "ok"
        except SafeHttpFetchError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(run, range(6)))

    assert results.count("ok") == 2
    assert results.count("provider_rate_limited") == 4
    assert runtime.before_calls == 6


def test_one_token_per_hop_regardless_of_candidate_ip_count(
    authority, monkeypatch
):
    runtime = _CountingRuntime()
    policy = _issue(authority, runtime)
    target = PinnedTarget(
        url="https://api.example.com/jobs",
        host="api.example.com",
        port=443,
        addresses=("8.8.8.8", "8.8.4.4", "1.1.1.1"),
        selected="8.8.8.8",
    )

    def fake_resolve(*_args, **_kwargs):
        assert runtime.before_calls == 1
        return target

    monkeypatch.setattr(http_safety, "resolve_and_pin", fake_resolve)

    recorded: dict[str, object] = {}

    class _FakeBackend:
        def __init__(self, pins, *, deadline=None, max_attempts=8):
            recorded["pins"] = dict(pins)

        def connect_tcp(self, *_args, **_kwargs):
            raise httpcore.ConnectError("blocked")

        def connect_unix_socket(self, *_args, **_kwargs):
            raise httpcore.ConnectError("blocked")

        def sleep(self, _seconds):
            pass

    monkeypatch.setattr(http_safety, "PinnedNetworkBackend", _FakeBackend)

    client = SafeHttpClient(resolver=lambda _host: ["8.8.8.8"])
    bind_budget(client, source_id="source-a")
    with pytest.raises(SafeHttpFetchError) as caught:
        client._fetch_bytes_pinned(
            "https://api.example.com/jobs",
            policy=policy,
            content_types=policy.json_content_types,
            accept="application/json",
        )

    assert caught.value.code == "connection_failed"
    assert runtime.before_calls == 1
    pins = recorded["pins"]
    assert len(pins[("api.example.com", 443)]) == 3


def test_missing_runtime_is_explicit_and_bounded(authority):
    policy = _issue(authority, None, max_redirects=2)
    assert policy.runtime is None
    client = _client(
        [
            ("redirect", "/a", 302),
            ("redirect", "/b", 302),
            ("redirect", "/c", 302),
        ]
    )

    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/jobs",
            policy=policy,
            source_id="source-a",
        )

    assert caught.value.code == "too_many_redirects"
    assert len(client.hops) == 3

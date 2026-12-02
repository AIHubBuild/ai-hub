"""Stage 3B adversarial tests: trusted budget enforcement at fetch boundaries.

All tests are offline. Scripted clients replace only the pinned send step;
real policy validation, budget binding/revalidation, per-hop rate limiting,
DNS validation and deadline checks run.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import time

import pytest

from app.domains.job_discovery.budget import (
    ExecutionBudget,
    ExecutionBudgetAuthority,
    InvalidExecutionBudgetError,
)
from app.domains.job_discovery.http_runtime import (
    ProviderRuntime,
    ProviderRuntimePolicy,
)
from app.domains.job_discovery.http_safety import (
    Deadline,
    FetchedResponse,
    FetchPolicy,
    FetchPolicyAuthority,
    InvalidFetchPolicyError,
    SafeHttpClient,
    SafeHttpFetchError,
    UnsafeUrlError,
    _RedirectRequired,
)
from tests.budget_test_helpers import bind_budget


URL = "https://api.example.com/jobs"


def _ok() -> FetchedResponse:
    return FetchedResponse(
        body=b'{"ok": true}',
        status=200,
        headers=((b"content-type", b"application/json"),),
    )


def _policy(authority, *, source_id="source-a", runtime=None):
    return authority.issue(
        source_id=source_id,
        provider="custom",
        base_url="https://api.example.com",
        runtime=runtime,
    )


class _ScriptedClient(SafeHttpClient):
    def __init__(self, script, **kwargs):
        kwargs.setdefault("resolver", lambda _host: ["8.8.8.8"])
        super().__init__(**kwargs)
        self._script = list(script)
        self.hops: list[str] = []

    def _transmit_pinned_request(
        self, target, *, deadline, policy, content_types, accept
    ):
        self.hops.append(target.url)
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
        if kind == "slow_ok":
            time.sleep(action[1])
            if deadline.expired():
                raise SafeHttpFetchError("request_timeout")
            return _ok()
        if kind == "slow_redirect":
            time.sleep(action[1])
            raise _RedirectRequired(
                action[2], action[3], base_url=target.url
            )
        return _ok()


class _NoNetworkClient(SafeHttpClient):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("resolver", lambda _host: ["8.8.8.8"])
        super().__init__(*args, **kwargs)
        self.sent = 0

    def _transmit_pinned_request(self, *args, **kwargs):
        self.sent += 1
        raise AssertionError("network send must not occur")


def test_missing_budget_fails_before_network():
    authority = FetchPolicyAuthority()
    policy = _policy(authority)
    resolved = []

    def resolver(host):
        resolved.append(host)
        return ["8.8.8.8"]

    client = _NoNetworkClient(resolver=resolver)
    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(URL, policy=policy, source_id="source-a")

    assert caught.value.code == "execution_budget_required"
    assert client.sent == 0
    assert resolved == []
    authority.revoke_all()


def test_connector_cannot_supply_budget_or_deadline():
    authority = FetchPolicyAuthority()
    policy = _policy(authority)
    client = SafeHttpClient(resolver=lambda _host: ["8.8.8.8"])

    with pytest.raises(TypeError):
        client.fetch_json(
            URL, policy=policy, source_id="source-a", budget=object()
        )
    with pytest.raises(TypeError):
        client.fetch_json(
            URL, policy=policy, source_id="source-a",
            deadline=Deadline(60),
        )
    authority.revoke_all()


def test_widened_or_altered_budget_cannot_be_bound():
    authority = ExecutionBudgetAuthority()
    scan_deadline = Deadline(60)
    legit = authority.issue(
        scan_id="scan-a",
        source_id="source-a",
        scan_deadline=scan_deadline,
        source_deadline=Deadline.at(scan_deadline.expires_at),
    )
    widened = replace(
        legit,
        scan_deadline_at=legit.scan_deadline_at + 3600,
        source_deadline_at=legit.source_deadline_at + 3600,
    )

    client = SafeHttpClient(resolver=lambda _host: ["8.8.8.8"])
    with pytest.raises(InvalidExecutionBudgetError, match="altered"):
        client._bind_execution_budget(
            widened, scan_id="scan-a", source_id="source-a"
        )

    client._bind_execution_budget(
        legit, scan_id="scan-a", source_id="source-a"
    )
    with pytest.raises(InvalidExecutionBudgetError, match="already bound"):
        client._bind_execution_budget(
            legit, scan_id="scan-a", source_id="source-a"
        )
    authority.revoke_all()


def test_forged_budget_cannot_be_bound():
    now = time.monotonic()
    forged = ExecutionBudget(
        scan_id="scan-a",
        source_id="source-a",
        scan_deadline_at=now + 60,
        source_deadline_at=now + 30,
    )
    client = SafeHttpClient(resolver=lambda _host: ["8.8.8.8"])
    with pytest.raises(InvalidExecutionBudgetError, match="untrusted"):
        client._bind_execution_budget(
            forged, scan_id="scan-a", source_id="source-a"
        )


def test_binding_uses_trusted_scan_and_source_ids():
    authority = ExecutionBudgetAuthority()
    scan_deadline = Deadline(60)
    budget = authority.issue(
        scan_id="budget-scan",
        source_id="budget-source",
        scan_deadline=scan_deadline,
        source_deadline=Deadline.at(scan_deadline.expires_at),
    )
    client = SafeHttpClient(resolver=lambda _host: ["8.8.8.8"])
    with pytest.raises(InvalidExecutionBudgetError, match="scan budget"):
        client._bind_execution_budget(
            budget, scan_id="trusted-scan", source_id="budget-source"
        )
    with pytest.raises(
        InvalidExecutionBudgetError, match="source budget"
    ):
        client._bind_execution_budget(
            budget, scan_id="budget-scan", source_id="trusted-source"
        )
    authority.revoke_all()


def test_policy_source_must_match_bound_budget():
    policies = FetchPolicyAuthority()
    policy_a = _policy(policies, source_id="source-a")
    policy_b = _policy(policies, source_id="source-b")
    client = _ScriptedClient([("ok",)])
    bind_budget(client, source_id="source-a")

    with pytest.raises(
        InvalidFetchPolicyError, match="bound execution budget"
    ):
        client.fetch_json(URL, policy=policy_b, source_id="source-b")

    assert policy_a.source_id == "source-a"
    assert client.hops == []
    policies.revoke_all()


def test_revoked_budget_fails_before_network():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    client = _ScriptedClient([("ok",)])
    budget_authority, _budget = bind_budget(
        client, source_id="source-a"
    )
    budget_authority.revoke_all()

    with pytest.raises(
        InvalidExecutionBudgetError, match="revoked"
    ):
        client.fetch_json(URL, policy=policy, source_id="source-a")

    assert client.hops == []
    policies.revoke_all()


def test_expired_budget_fails_before_network():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    client = _ScriptedClient([("ok",)])
    bind_budget(client, source_id="source-a", seconds=-1)

    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(URL, policy=policy, source_id="source-a")

    assert caught.value.code == "request_timeout"
    assert client.hops == []
    policies.revoke_all()


def test_dns_waiting_consumes_budget():
    def slow_resolver(_host):
        time.sleep(0.2)
        return ["8.8.8.8"]

    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    client = _ScriptedClient([("ok",)], resolver=slow_resolver)
    bind_budget(client, source_id="source-a", seconds=0.05)

    started = time.monotonic()
    with pytest.raises(UnsafeUrlError) as caught:
        client.fetch_json(URL, policy=policy, source_id="source-a")
    elapsed = time.monotonic() - started

    assert caught.value.code == "dns_timeout"
    assert client.hops == []
    assert elapsed < 0.18
    policies.revoke_all()


def test_rate_limit_waiting_consumes_budget():
    runtime = ProviderRuntime(
        ProviderRuntimePolicy(
            requests_per_second=0.001, burst=1, max_retries=0
        )
    )
    policies = FetchPolicyAuthority()
    policy = _policy(policies, runtime=runtime)
    client = _ScriptedClient([("ok",), ("ok",)])
    bind_budget(client, source_id="source-a", seconds=0.5)

    client.fetch_json(URL, policy=policy, source_id="source-a")
    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(URL, policy=policy, source_id="source-a")

    assert caught.value.code == "provider_rate_limited"
    assert len(client.hops) == 1
    policies.revoke_all()


def test_redirect_chain_stops_at_budget():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    client = _ScriptedClient(
        [("slow_redirect", 0.15, "/next", 302), ("ok",)]
    )
    bind_budget(client, source_id="source-a", seconds=0.05)

    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(URL, policy=policy, source_id="source-a")

    assert caught.value.code == "request_timeout"
    assert len(client.hops) == 1
    policies.revoke_all()


def test_retry_backoff_cannot_outlive_budget():
    runtime = ProviderRuntime(
        ProviderRuntimePolicy(
            requests_per_second=100,
            burst=100,
            max_retries=2,
            backoff_base_seconds=1.0,
            backoff_max_seconds=1.0,
        )
    )
    policies = FetchPolicyAuthority()
    policy = _policy(policies, runtime=runtime)
    client = _ScriptedClient(
        [("error", "connection_failed"), ("ok",)]
    )
    bind_budget(client, source_id="source-a", seconds=0.2)

    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(URL, policy=policy, source_id="source-a")

    assert caught.value.code == "connection_failed"
    assert len(client.hops) == 1
    policies.revoke_all()


def test_multiple_requests_share_source_budget():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    client = _ScriptedClient([("ok",), ("ok",)])
    bind_budget(client, source_id="source-a", seconds=0.05)

    client.fetch_json(URL, policy=policy, source_id="source-a")
    time.sleep(0.1)
    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(URL, policy=policy, source_id="source-a")

    assert caught.value.code == "request_timeout"
    assert len(client.hops) == 1
    policies.revoke_all()


def test_concurrent_scans_keep_independent_budgets():
    policies = FetchPolicyAuthority()
    policy_a = _policy(policies, source_id="source-a")
    policy_b = _policy(policies, source_id="source-b")
    client_a = _ScriptedClient([("ok",), ("ok",)])
    client_b = _ScriptedClient([("ok",), ("ok",)])
    authority_a, budget_a = bind_budget(
        client_a, scan_id="scan-a", source_id="source-a"
    )
    authority_b, budget_b = bind_budget(
        client_b, scan_id="scan-b", source_id="source-b"
    )
    assert budget_a.budget_id != budget_b.budget_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(
            client_a.fetch_json, URL,
            policy=policy_a, source_id="source-a",
        )
        future_b = pool.submit(
            client_b.fetch_json, URL,
            policy=policy_b, source_id="source-b",
        )
        assert future_a.result()[1] == 200
        assert future_b.result()[1] == 200

    authority_a.revoke_all()
    with pytest.raises(
        InvalidExecutionBudgetError, match="revoked"
    ):
        client_a.fetch_json(
            URL, policy=policy_a, source_id="source-a"
        )
    assert client_b.fetch_json(
        URL, policy=policy_b, source_id="source-b"
    )[1] == 200
    authority_b.revoke_all()
    policies.revoke_all()


def test_h01_policy_and_stage1_dns_enforced_with_bound_budget():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)

    untrusted_client = _NoNetworkClient(
        resolver=lambda _host: ["8.8.8.8"]
    )
    bind_budget(untrusted_client, source_id="source-a")
    untrusted = FetchPolicy(
        provider="custom",
        allowed_hosts=frozenset({"api.example.com"}),
    )
    with pytest.raises(InvalidFetchPolicyError, match="untrusted"):
        untrusted_client.fetch_json(
            URL, policy=untrusted, source_id="source-a"
        )
    assert untrusted_client.sent == 0

    dns_client = _ScriptedClient(
        [("ok",)], resolver=lambda _host: ["127.0.0.1"]
    )
    bind_budget(dns_client, source_id="source-a")
    with pytest.raises(UnsafeUrlError) as caught:
        dns_client.fetch_json(URL, policy=policy, source_id="source-a")
    assert caught.value.code == "unsafe_ip"
    assert dns_client.hops == []
    policies.revoke_all()


def test_h02_rate_limit_mid_redirect_with_bound_budget():
    runtime = ProviderRuntime(
        ProviderRuntimePolicy(
            requests_per_second=0.001, burst=1, max_retries=0
        )
    )
    policies = FetchPolicyAuthority()
    policy = _policy(policies, runtime=runtime)
    client = _ScriptedClient(
        [("redirect", "/next", 302), ("ok",)]
    )
    bind_budget(client, source_id="source-a", seconds=0.5)

    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(URL, policy=policy, source_id="source-a")

    assert caught.value.code == "provider_rate_limited"
    assert len(client.hops) == 1
    policies.revoke_all()

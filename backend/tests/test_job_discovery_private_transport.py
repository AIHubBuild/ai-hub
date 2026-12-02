"""H-03 3B remediation: private transport must enforce budget and H-01.

These tests call the real transport/security entries, using a test-only
``_transmit_pinned_request`` seam to avoid sockets. Every budget, policy,
deadline, DNS and rate-limit check above that seam still runs.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.domains.job_discovery.budget import (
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
    PinnedTarget,
    SafeHttpClient,
    SafeHttpFetchError,
    UnsafeUrlError,
    _RedirectRequired,
)
from tests.budget_test_helpers import bind_budget


URL = "https://api.example.com/jobs"
EVIL_URL = "https://evil.example/jobs"


def _ok() -> FetchedResponse:
    return FetchedResponse(
        body=b'{"ok": true}',
        status=200,
        headers=((b"content-type", b"application/json"),),
    )


def _text() -> FetchedResponse:
    return FetchedResponse(
        body=b"hello",
        status=200,
        headers=((b"content-type", b"text/html; charset=utf-8"),),
    )


def _target(url=URL, host="api.example.com") -> PinnedTarget:
    return PinnedTarget(
        url=url,
        host=host,
        port=443,
        addresses=("8.8.8.8",),
        selected="8.8.8.8",
    )


def _policy(authority, *, source_id="source-a", runtime=None):
    return authority.issue(
        source_id=source_id,
        provider="custom",
        base_url="https://api.example.com",
        runtime=runtime,
    )


class _ProbeClient(SafeHttpClient):
    """Test seam below the enforced transport entry."""

    def __init__(self, *, response=None, resolver=None, **kwargs):
        super().__init__(
            resolver=resolver or (lambda _host: ["8.8.8.8"]),
            **kwargs,
        )
        self.response = response or _ok()
        self.sent = 0
        self.on_transmit = None

    def _transmit_pinned_request(
        self, target, *, deadline, policy, content_types, accept
    ):
        self.sent += 1
        if self.on_transmit is not None:
            return self.on_transmit(self, target, deadline, policy)
        return self.response


def _fetched_context_deadline(budget) -> Deadline:
    return Deadline.at(
        min(budget.scan_deadline_at, budget.source_deadline_at)
    )


@pytest.mark.parametrize(
    "entry",
    [
        "_fetch_bytes_pinned",
        "_send_pinned_request",
        "_fetch_bytes_once",
        "fetch_json",
        "fetch_text",
    ],
)
def test_transport_entries_reject_missing_budget(entry):
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    resolved = []

    def resolver(host):
        resolved.append(host)
        return ["8.8.8.8"]

    client = _ProbeClient(resolver=resolver)
    kwargs = {
        "policy": policy,
        "content_types": policy.json_content_types,
        "accept": "application/json",
    }
    if entry in {"fetch_json", "fetch_text"}:
        kwargs = {"policy": policy, "source_id": "source-a"}

    with pytest.raises(SafeHttpFetchError) as caught:
        getattr(client, entry)(URL, **kwargs)

    assert caught.value.code == "execution_budget_required"
    assert client.sent == 0
    assert resolved == []
    policies.revoke_all()


def test_prepare_and_token_require_budget_before_dns():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    resolved = []

    def resolver(host):
        resolved.append(host)
        return ["8.8.8.8"]

    client = _ProbeClient(resolver=resolver)
    with pytest.raises(SafeHttpFetchError) as prepare_error:
        client._prepare_hop(URL, policy=policy)
    with pytest.raises(SafeHttpFetchError) as token_error:
        client._acquire_hop_token(policy)
    assert prepare_error.value.code == "execution_budget_required"
    assert token_error.value.code == "execution_budget_required"

    assert resolved == []
    assert client.sent == 0
    policies.revoke_all()


def test_transmit_rejects_missing_budget_before_network():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    client = SafeHttpClient(resolver=lambda _host: ["8.8.8.8"])

    with pytest.raises(SafeHttpFetchError) as caught:
        client._transmit_pinned_request(
            _target(),
            deadline=Deadline(5),
            policy=policy,
            content_types=policy.json_content_types,
            accept="application/json",
        )
    assert caught.value.code == "execution_budget_required"
    policies.revoke_all()


def test_transmit_rejects_widened_deadline():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    client = SafeHttpClient(resolver=lambda _host: ["8.8.8.8"])
    authority, _budget = bind_budget(client, source_id="source-a")

    with pytest.raises(SafeHttpFetchError) as caught:
        client._transmit_pinned_request(
            _target(),
            deadline=Deadline(100),
            policy=policy,
            content_types=policy.json_content_types,
            accept="application/json",
        )

    assert caught.value.code == "invalid_transport_deadline"
    authority.revoke_all()
    policies.revoke_all()


def test_transport_entries_no_longer_accept_caller_deadline():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    client = SafeHttpClient(resolver=lambda _host: ["8.8.8.8"])
    bind_budget(client, source_id="source-a")

    for call in (
        lambda: client._fetch_bytes_pinned(
            URL, deadline=Deadline(5), policy=policy,
            content_types=policy.json_content_types,
            accept="application/json",
        ),
        lambda: client._fetch_bytes_once(
            URL, deadline=Deadline(5), policy=policy,
            content_types=policy.json_content_types,
            accept="application/json",
        ),
        lambda: client._prepare_hop(
            URL, policy=policy, deadline=Deadline(5)
        ),
        lambda: client._acquire_hop_token(
            policy, deadline=Deadline(5)
        ),
    ):
        with pytest.raises(TypeError):
            call()
    policies.revoke_all()


def test_policy_replace_cannot_widen_before_transport():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    client = _ProbeClient()
    authority, budget = bind_budget(client, source_id="source-a")
    wider = replace(policy, allowed_hosts=frozenset({"evil.example"}))

    with pytest.raises(InvalidFetchPolicyError, match="altered"):
        client._fetch_bytes_pinned(
            EVIL_URL,
            policy=wider,
            content_types=wider.json_content_types,
            accept="application/json",
        )
    assert client.sent == 0

    direct_client = SafeHttpClient(resolver=lambda _host: ["8.8.8.8"])
    direct_authority, direct_budget = bind_budget(
        direct_client, source_id="source-a"
    )
    with pytest.raises(InvalidFetchPolicyError, match="altered"):
        direct_client._transmit_pinned_request(
            _target(EVIL_URL, "evil.example"),
            deadline=_fetched_context_deadline(direct_budget),
            policy=wider,
            content_types=wider.json_content_types,
            accept="application/json",
        )
    assert client.sent == 0
    authority.revoke_all()
    direct_authority.revoke_all()
    policies.revoke_all()


def test_untrusted_policy_rejected_at_transport():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    untrusted = FetchPolicy(
        provider="custom",
        allowed_hosts=frozenset({"api.example.com"}),
    )
    client = _ProbeClient()
    authority, _budget = bind_budget(client, source_id="source-a")

    with pytest.raises(InvalidFetchPolicyError, match="untrusted"):
        client._fetch_bytes_pinned(
            URL,
            policy=untrusted,
            content_types=untrusted.json_content_types,
            accept="application/json",
        )
    assert client.sent == 0
    authority.revoke_all()
    policies.revoke_all()


def test_stage1_private_dns_rejected_at_transport():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    client = _ProbeClient(resolver=lambda _host: ["127.0.0.1"])
    authority, _budget = bind_budget(client, source_id="source-a")

    with pytest.raises(UnsafeUrlError) as caught:
        client._fetch_bytes_pinned(
            URL,
            policy=policy,
            content_types=policy.json_content_types,
            accept="application/json",
        )
    assert caught.value.code == "unsafe_ip"
    assert client.sent == 0
    authority.revoke_all()
    policies.revoke_all()


def test_revocation_during_redirect_prevents_next_hop():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)
    client = _ProbeClient()
    authority, _budget = bind_budget(
        client, source_id="source-a", seconds=60
    )

    def on_transmit(probe, target, deadline, active_policy):
        authority.revoke_all()
        raise _RedirectRequired("/next", 302, base_url=target.url)

    client.on_transmit = on_transmit
    with pytest.raises(InvalidExecutionBudgetError, match="revoked"):
        client.fetch_json(URL, policy=policy, source_id="source-a")

    assert client.sent == 1
    policies.revoke_all()


def test_fetch_text_enforces_budget_and_policy():
    policies = FetchPolicyAuthority()
    policy = _policy(policies)

    no_budget = _ProbeClient(response=_text())
    with pytest.raises(SafeHttpFetchError) as caught:
        no_budget.fetch_text(
            URL, policy=policy, source_id="source-a"
        )
    assert caught.value.code == "execution_budget_required"
    assert no_budget.sent == 0

    client = _ProbeClient(response=_text())
    authority, _budget = bind_budget(client, source_id="source-a")
    text, status = client.fetch_text(
        URL, policy=policy, source_id="source-a"
    )
    assert (text, status) == ("hello", 200)
    assert client.sent == 1

    wider = replace(policy, allowed_hosts=frozenset({"evil.example"}))
    with pytest.raises(InvalidFetchPolicyError, match="altered"):
        client.fetch_text(
            EVIL_URL, policy=wider, source_id="source-a"
        )
    authority.revoke_all()
    policies.revoke_all()


def test_h02_rate_limit_still_applies_to_redirect_hops():
    runtime = ProviderRuntime(
        ProviderRuntimePolicy(
            requests_per_second=0.001, burst=1, max_retries=0
        )
    )
    policies = FetchPolicyAuthority()
    policy = _policy(policies, runtime=runtime)
    client = _ProbeClient()
    authority, _budget = bind_budget(
        client, source_id="source-a", seconds=0.5
    )
    def redirect_once(probe, target, deadline, active_policy):
        raise _RedirectRequired("/next", 302, base_url=target.url)

    client.on_transmit = redirect_once

    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(URL, policy=policy, source_id="source-a")

    assert caught.value.code == "provider_rate_limited"
    assert client.sent == 1
    authority.revoke_all()
    policies.revoke_all()

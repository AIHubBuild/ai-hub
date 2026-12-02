"""Normalisation and SSRF-safety tests."""

import gzip
import time
import zlib

import httpx
import pytest

from app.core.config import Settings
from app.domains.job_discovery.http_safety import (
    PROVIDER_HOST_ALLOWLIST,
    FetchedResponse,
    Deadline,
    FetchPolicy,
    FetchPolicyAuthority,
    SafeHttpClient,
    SafeHttpFetchError,
    UnsafeUrlError,
    _RedirectRequired,
    allowed_hosts_for_source,
    build_safe_http_client,
    is_public_ip,
    resolve_public_host,
    validate_provider_base_url,
    validate_url_for_fetch,
    validate_url_syntax,
)
from app.domains.job_discovery.normalization import (
    InvalidJobPostingError,
    build_normalized_posting,
    compute_content_hash,
    compute_dedupe_fingerprint,
    normalize_country_code,
    normalize_url,
    plain_text_from_html,
)
from tests.budget_test_helpers import bind_budget


def _posting(**overrides):
    data = {
        "external_posting_id": "job-1",
        "title": "IT Support Engineer",
        "description": "Support users with Active Directory.",
        "source_url": "https://example.com/jobs/1",
        "apply_url": "https://example.com/jobs/1/apply",
        "location_text": "Berlin, Germany",
        "city": "Berlin",
        "country_code": "DE",
    }
    data.update(overrides)
    return build_normalized_posting(**data)


def test_html_is_stripped_and_scripts_are_ignored():
    text, truncated = plain_text_from_html(
        "<p>Hello <script>alert(1)</script>"
        "<style>.x{}</style>World</p>",
        100,
    )
    assert "Hello" in text
    assert "World" in text
    assert "alert" not in text
    assert ".x" not in text
    assert truncated is False


def test_description_is_capped_and_flagged():
    posting = _posting(
        description="<p>" + ("a" * 5000) + "</p>",
        max_description_chars=100,
    )
    assert len(posting.description) <= 100
    assert posting.description_truncated is True


def test_invalid_source_url_is_rejected_and_bad_apply_url_dropped():
    with pytest.raises(InvalidJobPostingError):
        _posting(source_url="javascript:alert(1)")
    posting = _posting(apply_url="data:text/html,boom")
    assert posting.apply_url is None
    assert normalize_url("javascript:alert(1)") is None


def test_country_code_normalization():
    assert normalize_country_code("de") == "DE"
    assert normalize_country_code("DEU") is None
    assert normalize_country_code("") is None


def test_content_hash_and_fingerprint_are_stable():
    first = _posting(title="IT Support Engineer")
    second = _posting(title="IT Support Engineer")
    third = _posting(title="Senior Support Engineer")

    assert compute_content_hash(first) == compute_content_hash(second)
    assert compute_content_hash(first) != compute_content_hash(third)
    assert compute_dedupe_fingerprint("Example Company", first) == (
        compute_dedupe_fingerprint("  example   company ", second)
    )
    assert compute_dedupe_fingerprint("Example Company", first) != (
        compute_dedupe_fingerprint("Example Company", third)
    )


@pytest.mark.parametrize(
    "address,expected",
    [
        ("8.8.8.8", True),
        ("1.1.1.1", True),
        ("127.0.0.1", False),
        ("10.0.0.1", False),
        ("172.16.0.1", False),
        ("192.168.1.1", False),
        ("169.254.1.1", False),
        ("::1", False),
        ("2001:db8::1", False),
    ],
)
def test_public_ip_classification(address, expected):
    assert is_public_ip(address) is expected


def test_url_syntax_blocks_unsafe_shapes():
    with pytest.raises(UnsafeUrlError):
        validate_url_syntax("http://127.0.0.1", require_https=False)
    with pytest.raises(UnsafeUrlError):
        validate_url_syntax("https://localhost")
    with pytest.raises(UnsafeUrlError):
        validate_url_syntax("https://user:pass@example.com")
    with pytest.raises(UnsafeUrlError):
        validate_url_syntax("https://example.com:8443")
    with pytest.raises(UnsafeUrlError):
        validate_url_syntax("http://example.com")


def test_provider_host_allowlist():
    assert "boards-api.greenhouse.io" in PROVIDER_HOST_ALLOWLIST["greenhouse"]
    assert validate_provider_base_url(
        "greenhouse", "https://boards-api.greenhouse.io"
    ).host == "boards-api.greenhouse.io"
    with pytest.raises(UnsafeUrlError):
        validate_provider_base_url(
            "greenhouse", "https://evil.example.com"
        )
    with pytest.raises(UnsafeUrlError):
        validate_provider_base_url("custom", "https://careers.example.com")


def test_source_host_allowlist():
    assert allowed_hosts_for_source("greenhouse", None) == frozenset(
        {"boards-api.greenhouse.io"}
    )
    assert allowed_hosts_for_source(
        "custom", "https://careers.example.com/path"
    ) == frozenset({"careers.example.com"})
    with pytest.raises(UnsafeUrlError):
        allowed_hosts_for_source("custom", None)


def test_dns_resolution_rejects_private_addresses():
    with pytest.raises(UnsafeUrlError) as caught:
        resolve_public_host("api.example.com", resolver=lambda host: ["10.0.0.5"])
    assert caught.value.code == "unsafe_ip"

    with pytest.raises(UnsafeUrlError) as caught:
        resolve_public_host("api.example.com", resolver=lambda host: [])
    assert caught.value.code == "dns_resolution_failed"


_AUTHORITY = FetchPolicyAuthority()


def _policy(
    hosts, provider="custom", source_id="test-source", **kwargs
):
    base_url = (
        f"https://{next(iter(hosts))}" if provider == "custom" else None
    )
    return _AUTHORITY.issue(
        source_id=source_id,
        provider=provider,
        base_url=base_url,
        **kwargs,
    )


class _MockTransportSafeHttpClient(SafeHttpClient):
    """Test-only subclass; production has no injectable client path."""

    def __init__(self, handler, **kwargs):
        super().__init__(**kwargs)
        self._mock_client = httpx.Client(
            transport=httpx.MockTransport(handler),
            trust_env=False,
        )

    def fetch_json(self, url, *, policy):
        return super().fetch_json(
            url,
            policy=policy,
            source_id=policy.source_id,
        )

    def fetch_text(self, url, *, policy):
        return super().fetch_text(
            url,
            policy=policy,
            source_id=policy.source_id,
        )

    def _transmit_pinned_request(
        self, target, *, deadline, policy, content_types, accept
    ):
        with self._mock_client.stream(
            "GET",
            target.url,
            headers={
                "User-Agent": self._user_agent,
                "Accept": accept,
            },
            follow_redirects=False,
        ) as response:
            if response.status_code in {301, 302, 303, 307, 308}:
                raise _RedirectRequired(
                    response.headers.get("location"),
                    response.status_code,
                    base_url=target.url,
                )
            if response.status_code != 200:
                raise SafeHttpFetchError(
                    "http_error", status=response.status_code
                )
            if deadline.expired():
                raise SafeHttpFetchError("request_timeout")
            data = response.content
            if len(data) > policy.max_encoded_response_bytes:
                raise SafeHttpFetchError("response_too_large")
            return FetchedResponse(
                body=data,
                status=response.status_code,
                headers=tuple(response.headers.raw),
            )


def _client(
    handler, *, resolver, max_response_bytes=1000, seconds=60.0
):
    client = _MockTransportSafeHttpClient(
        handler,
        resolver=resolver,
        max_response_bytes=max_response_bytes,
    )
    bind_budget(client, seconds=seconds)
    return client


def test_safe_client_rejects_private_dns_before_request():
    called = {"count": 0}

    def handler(request):
        called["count"] += 1
        return httpx.Response(200, json={"ok": True})

    client = _client(
        handler, resolver=lambda host: ["127.0.0.1"]
    )
    with pytest.raises(UnsafeUrlError) as caught:
        client.fetch_json(
            "https://api.example.com/jobs",
            policy=_policy({"api.example.com"}),
        )
    assert caught.value.code == "unsafe_ip"
    assert called["count"] == 0


def test_safe_client_rejects_redirect_to_private_address():
    def handler(request):
        return httpx.Response(
            302, headers={"location": "https://127.0.0.1/secret"}
        )

    client = _client(handler, resolver=lambda host: ["8.8.8.8"])
    with pytest.raises(UnsafeUrlError) as caught:
        client.fetch_json(
            "https://api.example.com/jobs",
            policy=_policy({"api.example.com"}),
        )
    assert caught.value.code == "unsafe_ip"


def test_safe_client_rejects_redirect_to_unapproved_host():
    def handler(request):
        return httpx.Response(
            302, headers={"location": "https://evil.example.com/secret"}
        )

    client = _client(handler, resolver=lambda host: ["8.8.8.8"])
    with pytest.raises(UnsafeUrlError) as caught:
        client.fetch_json(
            "https://api.example.com/jobs",
            policy=_policy({"api.example.com"}),
        )
    assert caught.value.code == "host_not_allowed"


def test_safe_client_follows_public_redirect():
    def handler(request):
        if request.url.host == "api.lever.co":
            return httpx.Response(
                302,
                headers={"location": "https://api.eu.lever.co/data"},
            )
        return httpx.Response(200, json={"jobs": []})

    client = _client(handler, resolver=lambda host: ["8.8.8.8"])
    payload, status = client.fetch_json(
        "https://api.lever.co/jobs",
        policy=_policy(
            {"api.lever.co", "api.eu.lever.co"}, provider="lever"
        ),
    )
    assert status == 200
    assert payload == {"jobs": []}


def test_safe_client_enforces_response_size():
    def handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=b'{"too":"large"}',
        )

    client = _client(
        handler, resolver=lambda host: ["8.8.8.8"], max_response_bytes=5
    )
    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/jobs",
            policy=_policy(
                {"api.example.com"}, max_decoded_response_bytes=5
            ),
        )
    assert caught.value.code == "response_too_large"


def test_validate_url_for_fetch_requires_public_resolution():
    validated = validate_url_for_fetch(
        "https://api.example.com/jobs",
        allowed_hosts={"api.example.com"},
        resolver=lambda host: ["8.8.8.8"],
    )
    assert validated.host == "api.example.com"
    with pytest.raises(UnsafeUrlError):
        validate_url_for_fetch(
            "https://api.example.com/jobs",
            allowed_hosts={"api.example.com"},
            resolver=lambda host: ["192.168.0.10"],
        )


def test_safe_client_factory_uses_settings():
    settings = Settings(
        _env_file=None,
        job_discovery_user_agent="TestAgent/1.0",
        job_discovery_http_timeout_seconds=5,
        job_discovery_max_response_bytes=4096,
    )
    client = build_safe_http_client(settings)
    assert client._user_agent == "TestAgent/1.0"
    assert not hasattr(client, "_max_redirects")
    assert client._max_response_bytes == 4096


def _json_response(body: bytes, **headers):
    return httpx.Response(
        200,
        headers={"content-type": "application/json", **headers},
        content=body,
    )


def test_json_sends_accept_and_accepts_json():
    captured = {}

    def handler(request):
        captured["accept"] = request.headers.get("accept")
        return _json_response(b'{"ok": true}')

    client = _client(handler, resolver=lambda _host: ["8.8.8.8"])
    payload, status = client.fetch_json(
        "https://api.example.com/data",
        policy=_policy({"api.example.com"}),
    )
    assert payload == {"ok": True}
    assert status == 200
    assert "application/json" in (captured["accept"] or "")


def test_json_rejects_text_html_even_if_body_is_json():
    def handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content=b'{"ok": true}',
        )

    client = _client(handler, resolver=lambda _host: ["8.8.8.8"])
    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/data",
            policy=_policy({"api.example.com"}),
        )
    assert caught.value.code == "unsupported_content_type"


def test_json_accepts_problem_json():
    def handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "application/problem+json"},
            content=b'{"ok": true}',
        )

    client = _client(handler, resolver=lambda _host: ["8.8.8.8"])
    payload, _ = client.fetch_json(
        "https://api.example.com/data",
        policy=_policy({"api.example.com"}),
    )
    assert payload == {"ok": True}


def test_missing_content_type_is_rejected():
    def handler(request):
        return httpx.Response(200, content=b'{"ok": true}')

    client = _client(handler, resolver=lambda _host: ["8.8.8.8"])
    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/data",
            policy=_policy({"api.example.com"}),
        )
    assert caught.value.code == "missing_content_type"


def test_text_rejects_binary_and_honours_charset():
    def binary_handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "application/octet-stream"},
            content=b"abc",
        )

    client = _client(binary_handler, resolver=lambda _host: ["8.8.8.8"])
    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_text(
            "https://api.example.com/data",
            policy=_policy({"api.example.com"}),
        )
    assert caught.value.code == "unsupported_content_type"

    def latin1_handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "text/plain; charset=iso-8859-1"},
            content=b"\xe9",
        )

    text, _ = _client(
        latin1_handler, resolver=lambda _host: ["8.8.8.8"]
    ).fetch_text(
        "https://api.example.com/data",
        policy=_policy({"api.example.com"}),
    )
    assert text == "\xe9"


def test_content_length_is_bounded_before_body_read():
    def handler(request):
        return httpx.Response(
            200,
            headers={
                "content-type": "application/json",
                "content-length": "1000",
            },
            content=b"{}",
        )

    client = _client(handler, resolver=lambda _host: ["8.8.8.8"])
    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/data",
            policy=_policy(
                {"api.example.com"}, max_encoded_response_bytes=10
            ),
        )
    assert caught.value.code == "response_too_large"


class _RawSafeHttpClient(SafeHttpClient):
    def __init__(self, *, body, headers, **kwargs):
        super().__init__(**kwargs)
        self._raw_body = body
        self._raw_headers = tuple(headers)

    def _transmit_pinned_request(
        self, target, *, deadline, policy, content_types, accept
    ):
        return FetchedResponse(
            body=self._raw_body,
            status=200,
            headers=self._raw_headers,
        )


def _raw_client(monkeypatch, *, body, headers):
    client = _RawSafeHttpClient(
        body=body,
        headers=headers,
        resolver=lambda _host: ["8.8.8.8"],
    )
    bind_budget(client)
    return client


def test_gzip_and_deflate_are_decoded_with_decoded_limit(monkeypatch):
    body = b'{"ok": true}'
    client = _raw_client(
        monkeypatch,
        body=gzip.compress(body),
        headers=(
            (b"content-type", b"application/json"),
            (b"content-encoding", b"gzip"),
        ),
    )
    payload, _ = client.fetch_json(
        "https://api.example.com/data",
        policy=_policy({"api.example.com"}, max_decoded_response_bytes=100),
        source_id="test-source",
    )
    assert payload == {"ok": True}

    deflate_client = _raw_client(
        monkeypatch,
        body=zlib.compress(body),
        headers=(
            (b"content-type", b"application/json"),
            (b"content-encoding", b"deflate"),
        ),
    )
    payload, _ = deflate_client.fetch_json(
        "https://api.example.com/data",
        policy=_policy({"api.example.com"}, max_decoded_response_bytes=100),
        source_id="test-source",
    )
    assert payload == {"ok": True}


def test_gzip_bomb_is_rejected_by_decoded_limit(monkeypatch):
    client = _raw_client(
        monkeypatch,
        body=gzip.compress(b'{"padding":"' + b"x" * 10000 + b'"}'),
        headers=(
            (b"content-type", b"application/json"),
            (b"content-encoding", b"gzip"),
        ),
    )
    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/data",
            policy=_policy(
                {"api.example.com"}, max_decoded_response_bytes=100
            ),
            source_id="test-source",
        )
    assert caught.value.code == "response_too_large"


def test_unsupported_and_malformed_content_encoding_rejected(monkeypatch):
    client = _raw_client(
        monkeypatch,
        body=b'{"ok": true}',
        headers=(
            (b"content-type", b"application/json"),
            (b"content-encoding", b"br"),
        ),
    )
    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/data",
            policy=_policy({"api.example.com"}),
            source_id="test-source",
        )
    assert caught.value.code == "unsupported_content_encoding"

    bad_gzip_client = _raw_client(
        monkeypatch,
        body=b"not-gzip",
        headers=(
            (b"content-type", b"application/json"),
            (b"content-encoding", b"gzip"),
        ),
    )
    with pytest.raises(SafeHttpFetchError) as caught:
        bad_gzip_client.fetch_json(
            "https://api.example.com/data",
            policy=_policy({"api.example.com"}),
            source_id="test-source",
        )
    assert caught.value.code == "invalid_compressed_response"


def test_total_deadline_aborts_slow_handler():
    def handler(request):
        time.sleep(0.2)
        return _json_response(b'{"ok": true}')

    client = _client(
        handler, resolver=lambda _host: ["8.8.8.8"], seconds=0.05
    )
    with pytest.raises(SafeHttpFetchError) as caught:
        client.fetch_json(
            "https://api.example.com/data",
            policy=_policy({"api.example.com"}),
        )
    assert caught.value.code in {"request_timeout", "read_timeout"}


def test_test_client_disables_ambient_proxy_environment():
    client = _client(
        lambda request: _json_response(b"{}"),
        resolver=lambda _host: ["8.8.8.8"],
    )
    assert client._mock_client.trust_env is False

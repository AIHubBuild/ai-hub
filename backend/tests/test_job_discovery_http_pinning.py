"""DNS rebinding and IP-pinning tests for the safe HTTP client.

All network activity is local: a loopback TLS server and test-only
network backends. No external DNS or provider requests are made.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ast
import inspect
from pathlib import Path
import socket
import ssl
import threading
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import (
    ExtendedKeyUsageOID,
    NameOID,
)
import httpcore
import pytest

from app.domains.job_discovery import http_safety
from app.domains.job_discovery.http_safety import (
    MAX_DNS_ADDRESSES,
    Deadline,
    FetchedResponse,
    FetchPolicy,
    FetchPolicyAuthority,
    InvalidFetchPolicyError,
    PinnedNetworkBackend,
    SafeHttpClient,
    SafeHttpFetchError,
    UnsafeUrlError,
    resolve_and_pin,
    validate_url_syntax,
)
from app.core.config import Settings
from app.domains.job_discovery.http_safety import build_safe_http_client
from tests.budget_test_helpers import bind_budget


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


# ---------------------------------------------------------------------------
# Certificate helpers for the local TLS server.
# ---------------------------------------------------------------------------


def _new_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _name(common_name: str):
    return x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, common_name)]
    )


def _write_key(path, key):
    path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )


def _write_cert(path, cert):
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _make_ca(tmp_path):
    key = _new_key()
    name = _name("Job Discovery Test CA")
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.BasicConstraints(ca=True, path_length=None),
            critical=True,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    ca_key = tmp_path / "ca-key.pem"
    ca_cert = tmp_path / "ca.pem"
    _write_key(ca_key, key)
    _write_cert(ca_cert, cert)
    return ca_cert, ca_key, key, cert


def _make_server_cert(tmp_path, hostname, ca_key, ca_cert):
    key = _new_key()
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(hostname))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(hostname)]),
            critical=False,
        )
        .add_extension(
            x509.BasicConstraints(ca=False, path_length=None),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    cert_path = tmp_path / f"{hostname}-cert.pem"
    key_path = tmp_path / f"{hostname}-key.pem"
    _write_cert(cert_path, cert)
    _write_key(key_path, key)
    return cert_path, key_path


class _JsonHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/slow":
            time.sleep(0.5)
        if self.path == "/slow-body":
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.flush()
            time.sleep(0.5)
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ssl.SSLError):
                return
            return
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/data")
            self.end_headers()
            return
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ssl.SSLError):
            return

    def log_message(self, *args):
        return


def _start_tls_server(cert_path, key_path, sni_names):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _JsonHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_path), str(key_path))
    context.set_servername_callback(
        lambda _sock, server_name, _context: sni_names.append(server_name)
    )
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


def _local_backend_factory(local_port, recorded_pins):
    class _LocalPinnedBackend(PinnedNetworkBackend):
        def __init__(self, pins, *, deadline=None, max_attempts=8):
            # Test-only mapping: record the real validated pins, but make
            # the local test backend connect to the loopback TLS server.
            remapped = {
                (host, local_port): ("127.0.0.1",)
                for (host, _port), _addresses in pins.items()
            }
            recorded_pins.append(dict(pins))
            super().__init__(
                remapped, deadline=deadline, max_attempts=max_attempts
            )

        def connect_tcp(
            self,
            host,
            port,
            timeout=None,
            local_address=None,
            socket_options=None,
        ):
            return super().connect_tcp(
                host,
                local_port,
                timeout,
                local_address,
                socket_options,
            )

        def _peer_is_valid(self, peer, addresses):
            # The local test server is loopback-only. Production backends
            # use the real public-IP peer validator.
            return True

    return _LocalPinnedBackend


# ---------------------------------------------------------------------------
# DNS validation and rebinding tests.
# ---------------------------------------------------------------------------


def test_mixed_public_and_private_dns_answers_are_rejected():
    with pytest.raises(UnsafeUrlError) as caught:
        resolve_and_pin(
            "https://api.example.com/jobs",
            allowed_hosts={"api.example.com"},
            resolver=lambda _host: ["8.8.8.8", "10.0.0.1"],
        )
    assert caught.value.code == "unsafe_ip"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "::1",
        "fc00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
    ],
)
def test_private_and_special_dns_answers_are_rejected(address):
    with pytest.raises(UnsafeUrlError) as caught:
        resolve_and_pin(
            "https://api.example.com/jobs",
            allowed_hosts={"api.example.com"},
            resolver=lambda _host: [address],
        )
    assert caught.value.code == "unsafe_ip"


def test_resolved_addresses_are_limited():
    many = [f"1.1.1.{index}" for index in range(1, 21)]
    target = resolve_and_pin(
        "https://api.example.com/jobs",
        allowed_hosts={"api.example.com"},
        resolver=lambda _host: many,
    )
    assert len(target.addresses) == MAX_DNS_ADDRESSES
    assert target.selected == target.addresses[0]


def test_dns_timeout_fails_closed():
    def slow_resolver(_host):
        time.sleep(0.2)
        return ["8.8.8.8"]

    with pytest.raises(UnsafeUrlError) as caught:
        resolve_and_pin(
            "https://api.example.com/jobs",
            allowed_hosts={"api.example.com"},
            resolver=slow_resolver,
            dns_timeout=0.01,
        )
    assert caught.value.code == "dns_timeout"


@pytest.mark.parametrize(
    "host",
    ["2130706433", "0x7f000001", "0177.0.0.1", "127.1"],
)
def test_non_canonical_numeric_hosts_are_rejected(host):
    with pytest.raises(UnsafeUrlError) as caught:
        validate_url_syntax(f"https://{host}/")
    assert caught.value.code == "non_canonical_host"


def test_fetch_policy_is_required_and_immutable():
    client = SafeHttpClient()
    with pytest.raises(TypeError):
        client.fetch_json("https://api.example.com/jobs")
    with pytest.raises(InvalidFetchPolicyError):
        FetchPolicy(provider="custom", allowed_hosts=set())
    with pytest.raises(InvalidFetchPolicyError):
        FetchPolicy(provider="custom", allowed_hosts=frozenset())
    with pytest.raises(InvalidFetchPolicyError):
        FetchPolicy(
            provider="greenhouse", allowed_hosts=frozenset({"evil.example"})
        )
    with pytest.raises(InvalidFetchPolicyError):
        FetchPolicy(
            provider="custom",
            allowed_hosts=frozenset({"a.example", "b.example"}),
        )


def test_production_has_no_proxy_configuration():
    root = Path(__file__).resolve().parents[1] / "app/domains/job_discovery"
    for path in root.rglob("*.py"):
        text = path.read_text()
        assert "trust_env=True" not in text, path
        assert "proxy=" not in text, path


def test_safe_http_client_has_no_proxy_parameters():
    params = inspect.signature(SafeHttpClient).parameters
    assert "proxy" not in params
    assert "trust_env" not in params


# ---------------------------------------------------------------------------
# Pinned backend tests.
# ---------------------------------------------------------------------------


class _LoopbackPinnedBackend(PinnedNetworkBackend):
    def _peer_is_valid(self, peer, addresses):
        return True


def test_pinned_backend_does_not_resolve_dns(monkeypatch):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("DNS was called during connection")
        ),
    )
    try:
        backend = _LoopbackPinnedBackend(
            {("api.example.com", port): ("127.0.0.1",)}
        )
        stream = backend.connect_tcp(
            "api.example.com", port, timeout=1.0
        )
        stream.close()
    finally:
        listener.close()


def test_pinned_backend_missing_pin_fails():
    backend = PinnedNetworkBackend({})
    with pytest.raises(httpcore.ConnectError):
        backend.connect_tcp("api.example.com", 443, timeout=1.0)


def test_pinned_backend_peer_mismatch_fails():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    class _MismatchBackend(PinnedNetworkBackend):
        def _peer_is_valid(self, peer, addresses):
            return False

    try:
        backend = _MismatchBackend(
            {("api.example.com", port): ("127.0.0.1",)}
        )
        with pytest.raises(httpcore.ConnectError):
            backend.connect_tcp("api.example.com", port, timeout=1.0)
    finally:
        listener.close()


def test_pinned_backend_connection_failure_is_bounded():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()

    backend = _LoopbackPinnedBackend(
        {("api.example.com", port): ("127.0.0.1",)}
    )
    with pytest.raises((httpcore.ConnectError, httpcore.ConnectTimeout)):
        backend.connect_tcp("api.example.com", port, timeout=0.2)


def test_pinned_backend_tries_multiple_validated_addresses():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        backend = _LoopbackPinnedBackend(
            {("api.example.com", port): ("127.0.0.2", "127.0.0.1")}
        )
        stream = backend.connect_tcp(
            "api.example.com", port, timeout=1.0
        )
        stream.close()
    finally:
        listener.close()


def test_pinned_backend_supports_ipv6_loopback():
    try:
        listener = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        listener.bind(("::1", 0))
        listener.listen(1)
    except OSError:
        pytest.skip("IPv6 loopback is not available")
    port = listener.getsockname()[1]
    try:
        backend = _LoopbackPinnedBackend(
            {("api.example.com", port): ("::1",)}
        )
        stream = backend.connect_tcp(
            "api.example.com", port, timeout=1.0
        )
        stream.close()
    finally:
        listener.close()


def test_production_backend_rejects_loopback_peer():
    """The test-only loopback mapping must not be active in production."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        backend = PinnedNetworkBackend(
            {("api.example.com", port): ("127.0.0.1",)}
        )
        with pytest.raises(httpcore.ConnectError):
            backend.connect_tcp("api.example.com", port, timeout=1.0)
    finally:
        listener.close()


def test_safe_http_client_has_no_injected_client_path():
    params = inspect.signature(SafeHttpClient).parameters
    assert "client" not in params
    assert "allow_injected_client" not in params
    with pytest.raises(TypeError):
        SafeHttpClient(client=object())  # type: ignore[call-arg]


def test_production_job_discovery_has_no_unpinned_client_path():
    root = Path(__file__).resolve().parents[1] / "app/domains/job_discovery"
    for path in root.rglob("*.py"):
        text = path.read_text()
        assert "allow_injected_client" not in text, path
        assert "_fetch_bytes_with_httpx" not in text, path
        assert "MockTransport" not in text, path
        if path.name != "http_safety.py":
            assert "httpx.Client(" not in text, path
    assert "import httpx" not in (
        root / "http_safety.py"
    ).read_text()


def test_fetch_bytes_always_uses_pinned_method(monkeypatch):
    client = SafeHttpClient(
        resolver=lambda _host: ["8.8.8.8"]
    )
    bind_budget(client, source_id="test-source")
    called = {"pinned": False}

    def fake_pinned(
        self, url, *, policy, content_types, accept
    ):
        called["pinned"] = True
        return FetchedResponse(
            body=b'{"ok": true}',
            status=200,
            headers=((b"content-type", b"application/json"),),
        )

    monkeypatch.setattr(
        SafeHttpClient, "_fetch_bytes_pinned", fake_pinned
    )
    payload, status = client.fetch_json(
        "https://api.example.com/data",
        policy=_policy({"api.example.com"}),
        source_id="test-source",
    )
    assert called["pinned"] is True
    assert payload == {"ok": True}
    assert status == 200


# ---------------------------------------------------------------------------
# Production SafeHttpClient path against a local TLS server.
# ---------------------------------------------------------------------------


def _client_context(ca_cert):
    return ssl.create_default_context(cafile=str(ca_cert))


def _run_pinned_tls_fetch(
    monkeypatch,
    tmp_path,
    *,
    server_hostname,
    path="/data",
    seconds=10.0,
):
    ca_cert, _ca_key, signing_key, signing_cert = _make_ca(tmp_path)
    cert_path, key_path = _make_server_cert(
        tmp_path, server_hostname, signing_key, signing_cert
    )
    sni_names: list[str | None] = []
    httpd, thread = _start_tls_server(cert_path, key_path, sni_names)
    recorded_pins: list[dict] = []
    try:
        local_port = httpd.server_address[1]
        monkeypatch.setattr(
            http_safety,
            "PinnedNetworkBackend",
            _local_backend_factory(local_port, recorded_pins),
        )
        context = _client_context(ca_cert)
        monkeypatch.setattr(
            http_safety, "build_ssl_context", lambda: context
        )
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("DNS was called during connection")
            ),
        )
        client = SafeHttpClient(
            resolver=lambda _host: ["93.184.216.34"],
            max_response_bytes=1000,
            )
        bind_budget(client, source_id="test-source", seconds=seconds)
        payload, status = client.fetch_json(
            f"https://api.example.com{path}",
            policy=_policy({"api.example.com"}),
            source_id="test-source",
        )
        return payload, status, sni_names, recorded_pins
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def test_safe_client_pins_and_verifies_local_tls(monkeypatch, tmp_path):
    payload, status, sni_names, recorded_pins = _run_pinned_tls_fetch(
        monkeypatch,
        tmp_path,
        server_hostname="api.example.com",
    )
    assert payload == {"ok": True}
    assert status == 200
    assert "api.example.com" in sni_names
    assert recorded_pins
    assert recorded_pins[0][("api.example.com", 443)] == (
        "93.184.216.34",
    )


def test_safe_client_repins_on_redirect(monkeypatch, tmp_path):
    payload, status, _sni_names, recorded_pins = _run_pinned_tls_fetch(
        monkeypatch,
        tmp_path,
        server_hostname="api.example.com",
        path="/redirect",
    )
    assert payload == {"ok": True}
    assert status == 200
    # Each redirect hop resolves and pins again.
    assert len(recorded_pins) == 2


def test_safe_client_rejects_wrong_host_certificate(monkeypatch, tmp_path):
    ca_cert, _ca_key, signing_key, signing_cert = _make_ca(tmp_path)
    cert_path, key_path = _make_server_cert(
        tmp_path, "other.example.com", signing_key, signing_cert
    )
    sni_names: list[str | None] = []
    httpd, thread = _start_tls_server(cert_path, key_path, sni_names)
    recorded_pins: list[dict] = []
    try:
        local_port = httpd.server_address[1]
        monkeypatch.setattr(
            http_safety,
            "PinnedNetworkBackend",
            _local_backend_factory(local_port, recorded_pins),
        )
        context = ssl.create_default_context(cafile=str(ca_cert))
        monkeypatch.setattr(
            http_safety, "build_ssl_context", lambda: context
        )
        client = SafeHttpClient(
            resolver=lambda _host: ["93.184.216.34"],
            max_response_bytes=1000,
            )
        bind_budget(client, source_id="test-source", seconds=10.0)
        with pytest.raises(SafeHttpFetchError) as caught:
            client.fetch_json(
                "https://api.example.com/data",
                policy=_policy({"api.example.com"}),
                source_id="test-source",
            )
        assert caught.value.code == "connection_failed"
        assert "127.0.0.1" not in str(caught.value)
        assert "93.184.216.34" not in str(caught.value)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def test_safe_client_rejects_untrusted_certificate(monkeypatch, tmp_path):
    _ca_cert, _ca_key, signing_key, signing_cert = _make_ca(tmp_path)
    cert_path, key_path = _make_server_cert(
        tmp_path, "api.example.com", signing_key, signing_cert
    )
    sni_names: list[str | None] = []
    httpd, thread = _start_tls_server(cert_path, key_path, sni_names)
    recorded_pins: list[dict] = []
    try:
        local_port = httpd.server_address[1]
        monkeypatch.setattr(
            http_safety,
            "PinnedNetworkBackend",
            _local_backend_factory(local_port, recorded_pins),
        )
        # Deliberately trust only the system store, not the test CA.
        context = ssl.create_default_context()
        monkeypatch.setattr(
            http_safety, "build_ssl_context", lambda: context
        )
        client = SafeHttpClient(
            resolver=lambda _host: ["93.184.216.34"],
            max_response_bytes=1000,
            )
        bind_budget(client, source_id="test-source", seconds=10.0)
        with pytest.raises(SafeHttpFetchError) as caught:
            client.fetch_json(
                "https://api.example.com/data",
                policy=_policy({"api.example.com"}),
                source_id="test-source",
            )
        assert caught.value.code == "connection_failed"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


# ---------------------------------------------------------------------------
# Regression / factory checks.
# ---------------------------------------------------------------------------


_FORBIDDEN_IMPORT_ROOTS = {
    "aiohttp",
    "http",
    "httpcore",
    "httpx",
    "importlib",
    "requests",
    "socket",
    "ssl",
    "urllib3",
}
_FORBIDDEN_ATTRIBUTES = {
    "_authority",
    "_policy_authority",
    "_validator",
    "_policy_registry",
    "_ISSUED_POLICIES",
    "_REGISTRY_LOCK",
    "_ISSUED_BUDGETS",
    "_BUDGET_LOCK",
    "_execution_budget",
    "_bind_execution_budget",
    "_clear_execution_budget",
    "_require_execution_budget",
    "_fetch_bytes",
    "_fetch_bytes_once",
    "_fetch_bytes_pinned",
    "_send_pinned_request",
    "_transmit_pinned_request",
    "_prepare_hop",
    "_acquire_hop_token",
    "__authority",
}
_POLICY_FIELDS = {
    "allowed_hosts",
    "runtime",
    "max_redirects",
    "max_encoded_response_bytes",
    "max_decoded_response_bytes",
    "json_content_types",
    "text_content_types",
    "allowed_content_encodings",
    "policy_id",
    "source_id",
}
_FORBIDDEN_DYNAMIC_NAMES = {
    "FetchPolicyAuthority",
    "SafeHttpClient",
    "FetchPolicy",
    "ExecutionBudgetAuthority",
    "ExecutionBudget",
    "build_safe_http_client",
    "resolve_and_pin",
    "PinnedTarget",
    "PinnedNetworkBackend",
}
_FORBIDDEN_CAPABILITY_ATTRIBUTES = {
    "FetchPolicyAuthority",
    "ExecutionBudgetAuthority",
}
_FORBIDDEN_CONSTRUCTED = {
    "FetchPolicyAuthority",
    "FetchPolicy",
    "SafeHttpClient",
    "ExecutionBudgetAuthority",
    "ExecutionBudget",
    "build_safe_http_client",
    "resolve_and_pin",
    "PinnedTarget",
    "PinnedNetworkBackend",
}
_GUARDED_IMPORTS = {
    "app.domains.job_discovery.http_safety": {
        "FetchPolicyAuthority",
        "_ISSUED_POLICIES",
        "_REGISTRY_LOCK",
        "build_safe_http_client",
        "resolve_and_pin",
        "PinnedTarget",
        "PinnedNetworkBackend",
    },
    "app.domains.job_discovery.budget": {
        "ExecutionBudgetAuthority",
        "_ISSUED_BUDGETS",
        "_BUDGET_LOCK",
    },
}
_FORBIDDEN_CALLS = {
    "aiohttp.ClientSession",
    "http.client.HTTPConnection",
    "http.client.HTTPSConnection",
    "httpx.AsyncClient",
    "httpx.Client",
    "requests.Session",
    "requests.get",
    "requests.post",
    "requests.request",
    "socket.create_connection",
    "socket.socket",
    "urllib.request.Request",
    "urllib.request.urlopen",
}


def _dotted_name(node) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return None


def _is_forbidden_import(name: str) -> bool:
    if not name:
        return False
    if name in _FORBIDDEN_IMPORT_ROOTS:
        return True
    if name == "urllib" or name == "urllib.request":
        return True
    return name.split(".")[0] in _FORBIDDEN_IMPORT_ROOTS


def _job_discovery_guard_paths(root: Path) -> list[Path]:
    paths = sorted((root / "connectors").rglob("*.py"))
    scans = root / "scans.py"
    if scans.exists():
        paths.append(scans)
    return paths


def _forbidden_aliases(tree) -> set[str]:
    """Collect names aliased to trusted capabilities in a module."""
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in _FORBIDDEN_CONSTRUCTED:
                    aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.Assign):
            names = [
                target.id
                for target in node.targets
                if isinstance(target, ast.Name)
            ]
            dotted = _dotted_name(node.value)
            if (
                names
                and dotted
                and dotted.rsplit(".", 1)[-1] in _FORBIDDEN_CONSTRUCTED
            ):
                aliases.update(names)
        elif isinstance(node, ast.AnnAssign):
            if not isinstance(node.target, ast.Name) or node.value is None:
                continue
            dotted = _dotted_name(node.value)
            if (
                dotted
                and dotted.rsplit(".", 1)[-1] in _FORBIDDEN_CONSTRUCTED
            ):
                aliases.add(node.target.id)
    return aliases


def _replace_aliases(tree) -> set[str]:
    """Collect names that resolve to dataclasses.replace in a module."""
    names = {"replace", "dataclasses.replace"}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and (node.module or "") == "dataclasses"
        ):
            for alias in node.names:
                if alias.name == "replace":
                    names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "dataclasses":
                    names.add(f"{alias.asname or alias.name}.replace")
    return names


def _assert_no_raw_http_imports(paths: list[Path]) -> None:
    for path in paths:
        is_orchestrator = path.name == "scans.py"
        tree = ast.parse(path.read_text(), filename=str(path))
        aliases = _forbidden_aliases(tree)
        replace_names = _replace_aliases(tree)
        guarded_names = _FORBIDDEN_CONSTRUCTED | _FORBIDDEN_ATTRIBUTES
        for node in ast.walk(tree):
            if (
                not is_orchestrator
                and isinstance(node, ast.Attribute)
                and node.attr in _FORBIDDEN_CAPABILITY_ATTRIBUTES
            ):
                raise AssertionError(
                    f"{path}:{node.lineno}: connectors must not reference "
                    f"trusted capability {node.attr!r}"
                )
            if (
                not is_orchestrator
                and isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in aliases
            ):
                raise AssertionError(
                    f"{path}:{node.lineno}: connectors must not construct "
                    f"{node.func.id!r} from a guarded capability alias"
                )
            if (
                not is_orchestrator
                and isinstance(node, ast.Call)
                and _dotted_name(node.func) in replace_names
                and any(
                    keyword.arg in _POLICY_FIELDS
                    or keyword.arg is None
                    for keyword in node.keywords
                )
            ):
                raise AssertionError(
                    f"{path}:{node.lineno}: connectors must not replace "
                    "policy fields via dataclasses.replace"
                )
            if (
                not is_orchestrator
                and isinstance(node, ast.Subscript)
                and isinstance(node.slice, ast.Constant)
                and node.slice.value in guarded_names
            ):
                value = node.value
                is_dict = (
                    isinstance(value, ast.Attribute)
                    and value.attr == "__dict__"
                )
                is_vars = (
                    isinstance(value, ast.Call)
                    and _dotted_name(value.func)
                    in {"vars", "globals", "locals"}
                )
                if is_dict or is_vars:
                    raise AssertionError(
                        f"{path}:{node.lineno}: connectors must not read "
                        "guarded capabilities through a dictionary"
                    )
            if (
                not is_orchestrator
                and isinstance(node, ast.Attribute)
                and node.attr in _FORBIDDEN_ATTRIBUTES
            ):
                raise AssertionError(
                    f"{path}:{node.lineno}: connectors must not access "
                    f"private policy authority attribute {node.attr!r}"
                )
            if (
                not is_orchestrator
                and isinstance(node, ast.Call)
                and _dotted_name(node.func) in {"getattr", "hasattr"}
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value
                in (_FORBIDDEN_ATTRIBUTES | _FORBIDDEN_DYNAMIC_NAMES)
            ):
                raise AssertionError(
                    f"{path}:{node.lineno}: connectors must not dynamically "
                    "access private policy authority state"
                )
            if (
                not is_orchestrator
                and isinstance(node, ast.ImportFrom)
                and (node.module or "") in _GUARDED_IMPORTS
                and any(
                    alias.name in _GUARDED_IMPORTS[node.module]
                    for alias in node.names
                )
            ):
                raise AssertionError(
                    f"{path}:{node.lineno}: connectors must not import "
                    "the policy authority or execution-budget authority"
                )
            if (
                not is_orchestrator
                and isinstance(node, ast.Call)
                and _dotted_name(node.func) is not None
                and _dotted_name(node.func).rsplit(".", 1)[-1]
                in _FORBIDDEN_CONSTRUCTED
            ):
                raise AssertionError(
                    f"{path}:{node.lineno}: connectors must not construct "
                    "HTTP clients, policies, or budgets directly"
                )
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not _is_forbidden_import(alias.name), (
                        f"{path}:{node.lineno}: forbidden import "
                        f"{alias.name!r}"
                    )
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue
                module = node.module or ""
                imported_names = {alias.name for alias in node.names}
                if module == "urllib" and imported_names & {
                    "request",
                    "error",
                }:
                    raise AssertionError(
                        f"{path}:{node.lineno}: forbidden import "
                        "from urllib import request/error"
                    )
                assert not _is_forbidden_import(module), (
                    f"{path}:{node.lineno}: forbidden import from "
                    f"{module!r}"
                )
            elif isinstance(node, ast.Call):
                name = _dotted_name(node.func)
                if name in {"importlib.import_module", "__import__"}:
                    target = None
                    if node.args and isinstance(node.args[0], ast.Constant):
                        target = node.args[0].value
                    if not isinstance(target, str) or _is_forbidden_import(
                        target
                    ):
                        raise AssertionError(
                            f"{path}:{node.lineno}: forbidden dynamic "
                            f"import {target!r}"
                        )
                if name in _FORBIDDEN_CALLS:
                    raise AssertionError(
                        f"{path}:{node.lineno}: forbidden HTTP client "
                        f"construction {name!r}"
                    )


def test_connectors_do_not_import_raw_http_clients():
    root = Path(__file__).resolve().parents[1] / "app/domains/job_discovery"
    paths = _job_discovery_guard_paths(root)
    assert any(path.name == "scans.py" for path in paths)
    _assert_no_raw_http_imports(paths)


def test_static_guard_detects_nested_direct_import(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "providers" / "greenhouse.py"
    bad.parent.mkdir(parents=True)
    bad.write_text("import httpx\n")
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="forbidden import"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_detects_urllib_request_import(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text("from urllib import request\n")
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="urllib"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_detects_dynamic_import(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text("importlib.import_module('httpx')\n")
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="forbidden dynamic import"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_detects_prohibited_client_construction(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text("requests.Session()\n")
    (root / "scans.py").write_text("")

    with pytest.raises(
        AssertionError, match="forbidden HTTP client construction"
    ):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_build_safe_http_client_has_no_client_parameter():
    params = inspect.signature(build_safe_http_client).parameters
    assert "client" not in params
    assert "allow_injected_client" not in params
    with pytest.raises(TypeError):
        build_safe_http_client(
            Settings(_env_file=None), client=object()
        )  # type: ignore[call-arg]


def test_build_safe_http_client_uses_pinned_factory_settings():
    settings = Settings(
        _env_file=None,
        job_discovery_user_agent="TestAgent/1.0",
        job_discovery_http_timeout_seconds=5,
        job_discovery_dns_timeout_seconds=2,
        job_discovery_connect_timeout_seconds=3,
        job_discovery_total_timeout_seconds=10,
        job_discovery_max_dns_addresses=4,
        job_discovery_max_connection_attempts=4,
        job_discovery_max_response_bytes=4096,
    )
    client = build_safe_http_client(settings)
    assert client._user_agent == "TestAgent/1.0"
    assert client._dns_timeout_seconds == 2
    assert client._connect_timeout_seconds == 3
    assert client._total_timeout_seconds == 10
    assert client._max_dns_addresses == 4
    assert client._max_connection_attempts == 4
    assert not hasattr(client, "_max_redirects")
    assert client._max_response_bytes == 4096
    assert not hasattr(client, "_client")


def test_safe_client_deadline_aborts_stalled_local_response(
    monkeypatch, tmp_path
):
    ca_cert, _ca_key, signing_key, signing_cert = _make_ca(tmp_path)
    cert_path, key_path = _make_server_cert(
        tmp_path, "api.example.com", signing_key, signing_cert
    )
    sni_names: list[str | None] = []
    httpd, thread = _start_tls_server(cert_path, key_path, sni_names)
    recorded_pins: list[dict] = []
    try:
        local_port = httpd.server_address[1]
        monkeypatch.setattr(
            http_safety,
            "PinnedNetworkBackend",
            _local_backend_factory(local_port, recorded_pins),
        )
        context = _client_context(ca_cert)
        monkeypatch.setattr(
            http_safety, "build_ssl_context", lambda: context
        )
        client = SafeHttpClient(
            resolver=lambda _host: ["93.184.216.34"],
            )
        bind_budget(client, source_id="test-source", seconds=0.1)
        with pytest.raises(SafeHttpFetchError) as caught:
            client.fetch_json(
                "https://api.example.com/slow",
                policy=_policy({"api.example.com"}),
                source_id="test-source",
            )
        assert caught.value.code in {
            "read_timeout",
            "request_timeout",
            "connect_timeout",
        }
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def test_safe_client_body_read_bounded_by_budget(monkeypatch, tmp_path):
    with pytest.raises(SafeHttpFetchError) as caught:
        _run_pinned_tls_fetch(
            monkeypatch,
            tmp_path,
            server_hostname="api.example.com",
            path="/slow-body",
            seconds=0.1,
        )
    assert caught.value.code in {"read_timeout", "request_timeout"}


def test_untrusted_policy_is_rejected_at_fetch_boundary():
    authority = FetchPolicyAuthority()
    client = SafeHttpClient(
        resolver=lambda _host: ["8.8.8.8"]
    )
    replacement = FetchPolicy(
        provider="custom",
        allowed_hosts=frozenset({"evil.example"}),
    )
    with pytest.raises(InvalidFetchPolicyError, match="untrusted"):
        client.fetch_json(
            "https://evil.example/data",
            policy=replacement,
            source_id="source-a",
        )


def test_altered_policy_and_widened_hosts_are_rejected():
    authority = FetchPolicyAuthority()
    policy = authority.issue(
        source_id="source-a",
        provider="custom",
        base_url="https://api.example.com",
    )
    altered = replace(
        policy, allowed_hosts=frozenset({"evil.example"})
    )
    client = SafeHttpClient(
        resolver=lambda _host: ["8.8.8.8"]
    )
    with pytest.raises(InvalidFetchPolicyError, match="altered"):
        client.fetch_json(
            "https://api.example.com/data",
            policy=altered,
            source_id="source-a",
        )


def test_policy_cannot_be_reused_for_another_source():
    authority = FetchPolicyAuthority()
    policy = authority.issue(
        source_id="source-a",
        provider="custom",
        base_url="https://api.example.com",
    )
    client = SafeHttpClient(
        resolver=lambda _host: ["8.8.8.8"]
    )
    with pytest.raises(InvalidFetchPolicyError, match="source policy"):
        client.fetch_json(
            "https://api.example.com/data",
            policy=policy,
            source_id="source-b",
        )


def test_missing_authority_and_revoked_policy_fail_closed():
    policy = FetchPolicy(
        provider="custom",
        allowed_hosts=frozenset({"api.example.com"}),
    )
    client = SafeHttpClient(resolver=lambda _host: ["8.8.8.8"])
    with pytest.raises(InvalidFetchPolicyError, match="untrusted"):
        client.fetch_json(
            "https://api.example.com/data",
            policy=policy,
            source_id="source-a",
        )

    authority = FetchPolicyAuthority()
    issued = authority.issue(
        source_id="source-a",
        provider="custom",
        base_url="https://api.example.com",
    )
    authority.revoke_all()
    bound_client = SafeHttpClient(
        resolver=lambda _host: ["8.8.8.8"]
    )
    with pytest.raises(InvalidFetchPolicyError, match="revoked"):
        bound_client.fetch_json(
            "https://api.example.com/data",
            policy=issued,
            source_id="source-a",
        )


def test_static_guard_rejects_connector_authority_construction(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "from app.domains.job_discovery.http_safety import "
        "FetchPolicyAuthority\nFetchPolicyAuthority()\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="policy authority"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_connector_direct_client_construction(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text("SafeHttpClient()\n")
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="construct"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_safe_http_client_exposes_no_authority_capability():
    client = SafeHttpClient()
    assert not hasattr(client, "__dict__")
    for name in (
        "_authority",
        "_policy_authority",
        "_validator",
        "_policy_registry",
        "__authority",
    ):
        assert not hasattr(client, name)
        with pytest.raises(AttributeError):
            setattr(client, name, object())
    with pytest.raises(AttributeError):
        client._authority.issue(source_id="x")


def test_static_guard_rejects_private_authority_access(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text("client._authority.issue(source_id='x')\n")
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="private policy authority"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_dynamic_authority_access(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text("getattr(client, '_authority')\n")
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="dynamically"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_module_private_registry_access(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text("import http_safety\nhttp_safety._ISSUED_POLICIES\n")
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="private policy authority"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_dynamic_authority_class_access(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text("getattr(http_safety, 'FetchPolicyAuthority')\n")
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="dynamically"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_private_registry_import(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "from app.domains.job_discovery.http_safety import "
        "_ISSUED_POLICIES\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="policy authority"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_budget_authority_import(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "from app.domains.job_discovery.budget import "
        "ExecutionBudgetAuthority\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="execution-budget authority"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_budget_construction(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text("ExecutionBudgetAuthority()\n")
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="budgets directly"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_budget_registry_access(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "import app.domains.job_discovery.budget as b\n"
        "b._ISSUED_BUDGETS\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="private policy authority"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_capability_alias_construction(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "import app.domains.job_discovery.budget as b\n"
        "A = b.ExecutionBudgetAuthority\nA()\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="trusted capability"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_capability_dict_subscript(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "import app.domains.job_discovery.budget as b\n"
        "b.__dict__['ExecutionBudgetAuthority']()\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="through a dictionary"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_aliased_budget_construction(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "from app.domains.job_discovery.budget import "
        "ExecutionBudget as EB\n"
        "EB(scan_id='s', source_id='x', "
        "scan_deadline_at=1.0, source_deadline_at=1.0)\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="guarded capability alias"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_policy_authority_alias(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "import app.domains.job_discovery.http_safety as h\n"
        "A = h.FetchPolicyAuthority\nA()\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="trusted capability"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_client_budget_binding(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "client._bind_execution_budget(budget, scan_id='s', source_id='x')\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="private policy authority"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


@pytest.mark.parametrize(
    "method",
    [
        "_fetch_bytes",
        "_fetch_bytes_once",
        "_fetch_bytes_pinned",
        "_send_pinned_request",
        "_transmit_pinned_request",
        "_prepare_hop",
        "_acquire_hop_token",
    ],
)
def test_static_guard_rejects_private_transport_methods(tmp_path, method):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(f"client.{method}(url, policy=policy)\n")
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="private policy authority"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_internal_factory_import(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "from app.domains.job_discovery.http_safety import "
        "build_safe_http_client\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="policy authority"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_dns_helper_import(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "from app.domains.job_discovery.http_safety import resolve_and_pin\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="policy authority"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_pinned_transport_construction(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "PinnedTarget(url='https://api.example.com/', host='api.example.com',"
        " port=443, addresses=('8.8.8.8',), selected='8.8.8.8')\n"
        "PinnedNetworkBackend({})\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="construct"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_policy_replace_widening(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "from dataclasses import replace\n"
        "wider = replace(policy, allowed_hosts=frozenset({'evil.example'}))\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="replace policy fields"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_policy_replace_module_alias(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "import dataclasses as dc\n"
        "wider = dc.replace(policy, runtime=None)\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="replace policy fields"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_dns_helper_attribute_call(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "import app.domains.job_discovery.http_safety as h\n"
        "h.resolve_and_pin(url, allowed_hosts={'api.example.com'})\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="construct"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_dns_helper_dynamic_access(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "import app.domains.job_discovery.http_safety as h\n"
        "getattr(h, 'resolve_and_pin')\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="dynamically"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_pinned_target_attribute_construction(
    tmp_path,
):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "import app.domains.job_discovery.http_safety as h\n"
        "h.PinnedTarget(url='u', host='h', port=443, addresses=('8.8.8.8',),"
        " selected='8.8.8.8')\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="construct"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))


def test_static_guard_rejects_policy_replace_unpacking(tmp_path):
    root = tmp_path / "job_discovery"
    bad = root / "connectors" / "bad.py"
    bad.parent.mkdir(parents=True)
    bad.write_text(
        "from dataclasses import replace\n"
        "w = replace(policy, **{'allowed_hosts': frozenset({'evil'})})\n"
    )
    (root / "scans.py").write_text("")

    with pytest.raises(AssertionError, match="replace policy fields"):
        _assert_no_raw_http_imports(_job_discovery_guard_paths(root))

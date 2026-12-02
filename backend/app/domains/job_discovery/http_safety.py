"""SSRF-safe URL, DNS, redirect, and response handling.

Phase 1 does not ship real provider connectors, but the fetch contract
must already enforce the security boundary those connectors will use:

- only HTTPS URLs without credentials;
- an exact provider host allowlist for ATS providers;
- DNS resolution of every host before it is contacted;
- rejection of private, loopback, link-local, multicast, reserved, and
  unspecified addresses;
- pinning of the validated IP addresses to the actual TCP connection;
- manual redirect following with the same checks on every hop;
- bounded redirects, response size, DNS timeout, and total timeout;
- explicit TLS certificate and hostname verification.

Callers must pass the approved provider or, for an approved custom career
page, an explicit host allowlist. This module performs no execution of
external content.
"""

from __future__ import annotations

from concurrent.futures import (
    ThreadPoolExecutor,
    TimeoutError as FuturesTimeoutError,
)
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Callable, Iterable, Mapping
import ipaddress
import json
import secrets
import select
import socket
import ssl
import threading
import time
from urllib.parse import urljoin, urlsplit, urlunsplit
import zlib

import httpcore

from app.core.config import Settings
from app.domains.job_discovery.http_runtime import (
    ProviderRuntime,
    ProviderRuntimeError,
)

if TYPE_CHECKING:
    from app.domains.job_discovery.budget import ExecutionBudget

MAX_URL_LENGTH = 1000
DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_DNS_TIMEOUT_SECONDS = 5.0
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10.0
DEFAULT_TOTAL_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_REDIRECTS = 3
DEFAULT_MAX_RESPONSE_BYTES = 5_000_000
DEFAULT_MAX_ENCODED_RESPONSE_BYTES = 5_000_000
DEFAULT_MAX_DECODED_RESPONSE_BYTES = 5_000_000
DEFAULT_JSON_CONTENT_TYPES = frozenset(
    {"application/json", "application/*+json"}
)
DEFAULT_TEXT_CONTENT_TYPES = frozenset(
    {
        "text/html",
        "text/plain",
        "text/xml",
        "application/xhtml+xml",
        "application/xml",
    }
)
DEFAULT_CONTENT_ENCODINGS = frozenset({"identity", "gzip", "deflate"})
MAX_DNS_ADDRESSES = 8
MAX_CONNECTION_ATTEMPTS = 8
MAX_DNS_WORKERS = 4

# Exact hostnames only. These are the documented public API hosts used by
# the Phase 2 connectors. Custom career pages must pass an explicit host
# allowlist derived from their admin-approved base URL.
PROVIDER_HOST_ALLOWLIST: dict[str, frozenset[str]] = {
    "greenhouse": frozenset({"boards-api.greenhouse.io"}),
    "lever": frozenset({"api.lever.co", "api.eu.lever.co"}),
    "ashby": frozenset({"api.ashbyhq.com"}),
    "smartrecruiters": frozenset({"api.smartrecruiters.com"}),
}

_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal")

Resolver = Callable[[str], Iterable[str]]

# A bounded pool prevents an unbounded number of blocking getaddrinfo calls
# from being started by concurrent scans. The permit is released when the
# worker actually completes, even if the caller timed out.
_DNS_EXECUTOR = ThreadPoolExecutor(
    max_workers=MAX_DNS_WORKERS, thread_name_prefix="jd-dns"
)
_DNS_PERMITS = threading.BoundedSemaphore(MAX_DNS_WORKERS)


class UnsafeUrlError(ValueError):
    """A URL failed scheme, host, DNS, allowlist, or IP validation."""

    def __init__(self, code: str, message: str = "Unsafe URL."):
        super().__init__(message)
        self.code = code


class InvalidFetchPolicyError(ValueError):
    """A fetch policy is missing, mutable, empty, or not exact."""


class SafeHttpFetchError(RuntimeError):
    """A bounded, SSRF-safe fetch failed."""

    def __init__(
        self,
        code: str,
        message: str = "Safe fetch failed.",
        *,
        status: int | None = None,
        retry_after_seconds: float | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retry_after_seconds = retry_after_seconds


class Deadline:
    """Monotonic wall-clock budget for one fetch."""

    def __init__(self, seconds: float):
        self._expires_at = time.monotonic() + max(0.0, float(seconds))

    @classmethod
    def at(cls, expires_at: float) -> "Deadline":
        """Create a deadline anchored to an absolute monotonic expiry."""
        instance = cls(0)
        instance._expires_at = float(expires_at)
        return instance

    def remaining(self) -> float:
        return max(0.0, self._expires_at - time.monotonic())

    def expired(self) -> bool:
        return self.remaining() <= 0.0

    @property
    def expires_at(self) -> float:
        """Absolute monotonic expiry, used to bind trusted budgets."""
        return self._expires_at


@dataclass(frozen=True)
class ValidatedUrl:
    url: str
    scheme: str
    host: str
    port: int | None


@dataclass(frozen=True)
class PinnedTarget:
    """A validated URL and the exact addresses allowed for this hop."""

    url: str
    host: str
    port: int
    addresses: tuple[str, ...]
    selected: str


def _default_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def _resolve_with_timeout(
    resolve: Resolver,
    host: str,
    timeout: float | None,
) -> list[str]:
    """Run a blocking resolver in a bounded worker with a deadline.

    This does not forcibly terminate a stuck libc getaddrinfo call. It does
    bound the caller and the number of concurrent in-flight lookups. If all
    workers are busy, the request fails closed rather than queueing without
    limit.
    """
    if timeout is None:
        timeout = DEFAULT_DNS_TIMEOUT_SECONDS
    timeout = max(0.001, float(timeout))

    if not _DNS_PERMITS.acquire(blocking=False):
        raise UnsafeUrlError("dns_busy")

    try:
        future = _DNS_EXECUTOR.submit(resolve, host)
    except Exception:
        _DNS_PERMITS.release()
        raise

    future.add_done_callback(lambda _future: _DNS_PERMITS.release())

    try:
        return list(future.result(timeout=timeout))
    except FuturesTimeoutError:
        future.cancel()
        raise UnsafeUrlError("dns_timeout") from None
    except (socket.gaierror, OSError) as exc:
        raise UnsafeUrlError("dns_resolution_failed") from exc


def is_public_ip(address: str) -> bool:
    """Return True only for globally routable unicast addresses."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
        and not getattr(ip, "is_site_local", False)
    )


def _blocked_hostname(host: str) -> bool:
    lowered = host.lower().rstrip(".")
    return lowered == "localhost" or lowered.endswith(_BLOCKED_HOST_SUFFIXES)


def _canonical_ip_literal(host: str) -> str | None:
    """Return the canonical address for an IP literal, else None.

    This also recognizes legacy numeric IPv4 spellings accepted by libc
    (decimal, hexadecimal, octal, and shortened forms). Those forms are
    rejected unless they are already the canonical dotted-decimal form.
    """
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        return socket.inet_ntoa(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def validate_url_syntax(
    url: str,
    *,
    allowed_hosts: frozenset[str] | set[str] | None = None,
    require_https: bool = True,
) -> ValidatedUrl:
    """Validate URL shape without performing DNS resolution."""
    raw = (url or "").strip()
    if not raw or len(raw) > MAX_URL_LENGTH:
        raise UnsafeUrlError("invalid_url")
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise UnsafeUrlError("invalid_url") from exc

    scheme = (parsed.scheme or "").lower()
    if require_https and scheme != "https":
        raise UnsafeUrlError("https_required")
    if scheme not in {"http", "https"}:
        raise UnsafeUrlError("unsupported_scheme")
    if parsed.username or parsed.password:
        raise UnsafeUrlError("credentials_not_allowed")

    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise UnsafeUrlError("missing_host")
    if "%" in host:
        raise UnsafeUrlError("invalid_host")
    if _blocked_hostname(host):
        raise UnsafeUrlError("blocked_hostname")

    literal = _canonical_ip_literal(host)
    if literal is not None:
        if literal != host:
            raise UnsafeUrlError("non_canonical_host")
        if not is_public_ip(literal):
            raise UnsafeUrlError("unsafe_ip")

    if allowed_hosts is not None and host not in allowed_hosts:
        raise UnsafeUrlError("host_not_allowed")

    try:
        port = parsed.port
    except ValueError as exc:
        raise UnsafeUrlError("invalid_port") from exc
    if port is not None and scheme == "https" and port != 443:
        raise UnsafeUrlError("unsupported_port")
    if port is not None and scheme == "http" and port not in {80, 443}:
        raise UnsafeUrlError("unsupported_port")

    netloc = host if port is None else f"{host}:{port}"
    normalized = urlunsplit((scheme, netloc, parsed.path or "/", parsed.query, ""))
    return ValidatedUrl(url=normalized, scheme=scheme, host=host, port=port)


def _resolve_public_addresses(
    host: str,
    *,
    resolver: Resolver | None = None,
    timeout: float | None = None,
) -> tuple[str, ...]:
    literal = _canonical_ip_literal(host)
    if literal is not None:
        if not is_public_ip(literal):
            raise UnsafeUrlError("unsafe_ip")
        return (literal,)

    resolve = resolver or _default_resolver
    try:
        addresses = _resolve_with_timeout(resolve, host, timeout)
    except UnsafeUrlError:
        raise
    except (socket.gaierror, OSError) as exc:
        raise UnsafeUrlError("dns_resolution_failed") from exc

    if not addresses:
        raise UnsafeUrlError("dns_resolution_failed")

    validated: list[str] = []
    for address in addresses:
        try:
            normalized = str(ipaddress.ip_address(address))
        except ValueError as exc:
            raise UnsafeUrlError("unsafe_ip") from exc
        if not is_public_ip(normalized):
            raise UnsafeUrlError("unsafe_ip")
        if normalized not in validated:
            validated.append(normalized)

    if not validated:
        raise UnsafeUrlError("dns_resolution_failed")
    return tuple(validated)


def resolve_public_host(
    host: str,
    *,
    resolver: Resolver | None = None,
    timeout: float | None = None,
) -> set[str]:
    """Resolve every address for a host and reject any unsafe address."""
    return set(
        _resolve_public_addresses(host, resolver=resolver, timeout=timeout)
    )


def validate_url_for_fetch(
    url: str,
    *,
    allowed_hosts: frozenset[str] | set[str] | None = None,
    resolver: Resolver | None = None,
    require_https: bool = True,
) -> ValidatedUrl:
    """Validate URL syntax and resolve every address before fetching."""
    validated = validate_url_syntax(
        url, allowed_hosts=allowed_hosts, require_https=require_https
    )
    _resolve_public_addresses(validated.host, resolver=resolver)
    return validated


def resolve_and_pin(
    url: str,
    *,
    allowed_hosts: frozenset[str] | set[str],
    resolver: Resolver | None = None,
    deadline: Deadline | None = None,
    dns_timeout: float = DEFAULT_DNS_TIMEOUT_SECONDS,
    max_addresses: int = MAX_DNS_ADDRESSES,
    require_https: bool = True,
) -> PinnedTarget:
    """Validate a URL and return the exact addresses allowed for this hop.

    The client calls this with a deadline derived from the trusted bound
    execution budget. Connectors must not call this DNS helper directly; the
    W-02 guard rejects connector access. Same-process Python can still bypass
    static guards through reflection, so this is defense-in-depth, not a
    capability boundary.
    """
    if not allowed_hosts:
        raise UnsafeUrlError("allowlist_required")

    validated = validate_url_syntax(
        url, allowed_hosts=allowed_hosts, require_https=require_https
    )
    timeout = dns_timeout
    if deadline is not None:
        timeout = min(timeout, deadline.remaining())
    if timeout <= 0:
        raise UnsafeUrlError("dns_timeout")

    addresses = _resolve_public_addresses(
        validated.host, resolver=resolver, timeout=timeout
    )
    limit = max(1, int(max_addresses))
    addresses = addresses[:limit]
    port = validated.port or (443 if validated.scheme == "https" else 80)
    return PinnedTarget(
        url=validated.url,
        host=validated.host,
        port=port,
        addresses=addresses,
        selected=addresses[0],
    )


def provider_allowed_hosts(provider: str) -> frozenset[str]:
    """Return the exact host allowlist for a known ATS provider."""
    hosts = PROVIDER_HOST_ALLOWLIST.get(provider)
    if hosts is None:
        raise UnsafeUrlError("unknown_provider")
    return hosts


def validate_provider_base_url(provider: str, base_url: str) -> ValidatedUrl:
    """Validate an ATS base URL against the provider allowlist.

    DNS is intentionally not resolved here: admin configuration must not
    depend on a live network. DNS and redirects are validated at fetch
    time by ``SafeHttpClient``.
    """
    return validate_url_syntax(
        base_url, allowed_hosts=provider_allowed_hosts(provider)
    )


def allowed_hosts_for_source(
    provider: str, base_url: str | None
) -> frozenset[str]:
    """Return the exact fetch allowlist for an approved source.

    ATS providers use their fixed public API hosts. A custom career page
    is restricted to the exact host of its admin-approved base URL.
    """
    if provider == "custom":
        if not base_url:
            raise UnsafeUrlError("missing_base_url")
        validated = validate_url_syntax(base_url, require_https=True)
        return frozenset({validated.host})
    return provider_allowed_hosts(provider)


@dataclass(frozen=True)
class FetchPolicy:
    """Immutable exact policy for one production fetch context."""

    provider: str
    allowed_hosts: frozenset[str]
    json_content_types: frozenset[str] = DEFAULT_JSON_CONTENT_TYPES
    text_content_types: frozenset[str] = DEFAULT_TEXT_CONTENT_TYPES
    allowed_content_encodings: frozenset[str] = DEFAULT_CONTENT_ENCODINGS
    max_encoded_response_bytes: int = DEFAULT_MAX_ENCODED_RESPONSE_BYTES
    max_decoded_response_bytes: int = DEFAULT_MAX_DECODED_RESPONSE_BYTES
    max_redirects: int = DEFAULT_MAX_REDIRECTS
    runtime: ProviderRuntime | None = None
    policy_id: str | None = None
    source_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.allowed_hosts, frozenset):
            raise InvalidFetchPolicyError(
                "allowed_hosts must be an immutable frozenset."
            )
        if not self.allowed_hosts:
            raise InvalidFetchPolicyError("allowed_hosts must not be empty.")
        for host in self.allowed_hosts:
            if (
                not isinstance(host, str)
                or not host
                or host != host.lower().rstrip(".")
                or "*" in host
                or "/" in host
                or ":" in host
                or host.startswith(".")
                or any(char.isspace() for char in host)
            ):
                raise InvalidFetchPolicyError(
                    "allowed_hosts must contain exact lowercase hostnames."
                )
        expected = PROVIDER_HOST_ALLOWLIST.get(self.provider)
        if expected is not None and self.allowed_hosts != expected:
            raise InvalidFetchPolicyError(
                "allowed_hosts must exactly match the provider allowlist."
            )
        if self.provider not in PROVIDER_HOST_ALLOWLIST and self.provider != "custom":
            raise InvalidFetchPolicyError("unknown provider.")
        if self.provider == "custom" and len(self.allowed_hosts) != 1:
            raise InvalidFetchPolicyError(
                "custom policies require exactly one approved host."
            )
        for value, name in (
            (self.json_content_types, "json_content_types"),
            (self.text_content_types, "text_content_types"),
            (self.allowed_content_encodings, "allowed_content_encodings"),
        ):
            if not isinstance(value, frozenset) or not value:
                raise InvalidFetchPolicyError(
                    f"{name} must be a non-empty frozenset."
                )
        if self.max_encoded_response_bytes < 1:
            raise InvalidFetchPolicyError("max_encoded_response_bytes invalid.")
        if self.max_decoded_response_bytes < 1:
            raise InvalidFetchPolicyError("max_decoded_response_bytes invalid.")
        if self.max_redirects < 0:
            raise InvalidFetchPolicyError("max_redirects invalid.")
        if (self.policy_id is None) != (self.source_id is None):
            raise InvalidFetchPolicyError(
                "policy_id and source_id must be set together."
            )
        if self.policy_id is not None and (
            not isinstance(self.policy_id, str) or not self.policy_id
        ):
            raise InvalidFetchPolicyError("policy_id invalid.")
        if self.source_id is not None and (
            not isinstance(self.source_id, str) or not self.source_id
        ):
            raise InvalidFetchPolicyError("source_id invalid.")

    @classmethod
    def for_source(cls, provider: str, base_url: str | None, **kwargs) -> "FetchPolicy":
        return cls(
            provider=provider,
            allowed_hosts=allowed_hosts_for_source(provider, base_url),
            **kwargs,
        )


_ISSUED_POLICIES: dict[str, FetchPolicy] = {}
_REGISTRY_LOCK = threading.Lock()


def _snapshot_matches(policy: FetchPolicy, snapshot: FetchPolicy) -> bool:
    return (
        policy.provider == snapshot.provider
        and policy.allowed_hosts == snapshot.allowed_hosts
        and policy.json_content_types == snapshot.json_content_types
        and policy.text_content_types == snapshot.text_content_types
        and policy.allowed_content_encodings
        == snapshot.allowed_content_encodings
        and policy.max_encoded_response_bytes
        == snapshot.max_encoded_response_bytes
        and policy.max_decoded_response_bytes
        == snapshot.max_decoded_response_bytes
        and policy.max_redirects == snapshot.max_redirects
        and policy.runtime is snapshot.runtime
        and policy.source_id == snapshot.source_id
    )


def _validate_registered_policy(
    policy: FetchPolicy, *, source_id: str
) -> FetchPolicy:
    """Validate a policy against the trusted process registry.

    This is the network-fetch-boundary check. It does not issue policies.
    """
    if not isinstance(policy, FetchPolicy):
        raise InvalidFetchPolicyError("FetchPolicy is required.")
    if not isinstance(source_id, str) or not source_id:
        raise InvalidFetchPolicyError("source_id is required.")
    if not policy.policy_id:
        raise InvalidFetchPolicyError("untrusted policy.")
    with _REGISTRY_LOCK:
        snapshot = _ISSUED_POLICIES.get(policy.policy_id)
    if snapshot is None:
        raise InvalidFetchPolicyError("untrusted or revoked policy.")
    if policy.source_id != source_id or snapshot.source_id != source_id:
        raise InvalidFetchPolicyError("source policy mismatch.")
    if not _snapshot_matches(policy, snapshot):
        raise InvalidFetchPolicyError("altered policy.")
    return snapshot


class FetchPolicyAuthority:
    """Orchestration-only policy issuance capability.

    The authority is never stored on SafeHttpClient. It registers issued
    policies in a process registry; SafeHttpClient can only validate
    registered policies at the fetch boundary. It cannot issue policies.
    """

    def __init__(self) -> None:
        self._issued_ids: set[str] = set()

    def issue(
        self,
        *,
        source_id: str,
        provider: str,
        base_url: str | None,
        **kwargs,
    ) -> FetchPolicy:
        if not isinstance(source_id, str) or not source_id:
            raise InvalidFetchPolicyError("source_id is required.")
        if "policy_id" in kwargs or "source_id" in kwargs:
            raise InvalidFetchPolicyError("authority owns policy identity.")
        policy = FetchPolicy(
            provider=provider,
            allowed_hosts=allowed_hosts_for_source(provider, base_url),
            policy_id=secrets.token_urlsafe(24),
            source_id=source_id,
            **kwargs,
        )
        with _REGISTRY_LOCK:
            _ISSUED_POLICIES[policy.policy_id] = replace(policy)
            self._issued_ids.add(policy.policy_id)
        return policy

    def validate(
        self, policy: FetchPolicy, *, source_id: str
    ) -> FetchPolicy:
        return _validate_registered_policy(policy, source_id=source_id)

    def revoke_all(self) -> None:
        with _REGISTRY_LOCK:
            for policy_id in self._issued_ids:
                _ISSUED_POLICIES.pop(policy_id, None)
            self._issued_ids.clear()


@dataclass(frozen=True)
class FetchedResponse:
    body: bytes
    status: int
    headers: tuple[tuple[bytes, bytes], ...]


def build_ssl_context() -> ssl.SSLContext:
    """Create an explicit verifying TLS context for pinned connections.

    Certificate and hostname verification stay enabled. The pinned IP is
    used only for the TCP connection; the original hostname is passed by
    httpcore as ``server_hostname`` for SNI and certificate checks.
    """
    context = ssl.create_default_context()
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


class _PinnedNetworkStream(httpcore.NetworkStream):
    """Minimal synchronous socket stream used by pinned connections."""

    def __init__(self, sock: socket.socket, deadline: Deadline | None = None):
        self._sock = sock
        self._deadline = deadline

    def _effective_timeout(self, timeout: float | None) -> float | None:
        if self._deadline is None:
            return timeout
        remaining = self._deadline.remaining()
        if remaining <= 0:
            raise socket.timeout("Deadline exceeded.")
        return remaining if timeout is None else min(timeout, remaining)

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        try:
            self._sock.settimeout(self._effective_timeout(timeout))
            return self._sock.recv(max_bytes)
        except socket.timeout as exc:
            raise httpcore.ReadTimeout("Read timed out.") from exc
        except OSError as exc:
            raise httpcore.ReadError("Read failed.") from exc

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if not buffer:
            return
        try:
            self._sock.settimeout(self._effective_timeout(timeout))
            while buffer:
                sent = self._sock.send(buffer)
                if sent <= 0:
                    raise httpcore.WriteError("Write made no progress.")
                buffer = buffer[sent:]
        except socket.timeout as exc:
            raise httpcore.WriteTimeout("Write timed out.") from exc
        except OSError as exc:
            raise httpcore.WriteError("Write failed.") from exc

    def close(self) -> None:
        self._sock.close()

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> "_PinnedNetworkStream":
        if isinstance(self._sock, ssl.SSLSocket):  # pragma: no cover
            raise httpcore.ConnectError(
                "Nested TLS is not supported for pinned connections."
            )
        try:
            self._sock.settimeout(self._effective_timeout(timeout))
            sock = ssl_context.wrap_socket(
                self._sock, server_hostname=server_hostname
            )
        except socket.timeout as exc:
            self.close()
            raise httpcore.ConnectTimeout("TLS handshake timed out.") from exc
        except OSError as exc:
            self.close()
            raise httpcore.ConnectError("TLS handshake failed.") from exc
        return _PinnedNetworkStream(sock, self._deadline)

    def get_extra_info(self, info: str):
        if info == "ssl_object":
            return getattr(self._sock, "_sslobj", None)
        if info == "socket":
            return self._sock
        if info == "client_addr":
            try:
                return self._sock.getsockname()
            except OSError:  # pragma: no cover
                return None
        if info == "server_addr":
            try:
                return self._sock.getpeername()
            except OSError:  # pragma: no cover
                return None
        if info == "is_readable":
            try:
                readable, _, _ = select.select([self._sock], [], [], 0)
                return bool(readable)
            except (OSError, ValueError):  # pragma: no cover
                return False
        return None


class PinnedNetworkBackend(httpcore.NetworkBackend):
    """Network backend that only connects to pre-validated pinned IPs.

    No DNS lookup is performed here. The pin map is produced by
    ``resolve_and_pin`` for one hop and is not reused across redirects.
    """

    def __init__(
        self,
        pins: Mapping[tuple[str, int], Iterable[str]],
        *,
        deadline: Deadline | None = None,
        max_attempts: int = MAX_CONNECTION_ATTEMPTS,
    ):
        self._pins = {
            (str(host).lower().rstrip("."), int(port)): tuple(addresses)
            for (host, port), addresses in pins.items()
        }
        self._deadline = deadline
        self._max_attempts = max(1, int(max_attempts))

    def _peer_is_valid(self, peer: str, addresses: tuple[str, ...]) -> bool:
        try:
            peer_ip = ipaddress.ip_address(peer)
        except ValueError:
            return False
        if not is_public_ip(str(peer_ip)):
            return False
        for address in addresses:
            try:
                if peer_ip == ipaddress.ip_address(address):
                    return True
            except ValueError:
                continue
        return False

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable | None = None,
    ) -> httpcore.NetworkStream:
        key = (str(host).lower().rstrip("."), int(port))
        addresses = self._pins.get(key)
        if not addresses:
            raise httpcore.ConnectError("No pinned address for this host.")

        last_error: BaseException | None = None
        for address in addresses[: self._max_attempts]:
            remaining = (
                self._deadline.remaining()
                if self._deadline is not None
                else None
            )
            if remaining is not None and remaining <= 0:
                raise httpcore.ConnectTimeout("Connection deadline exceeded.")
            attempt_timeout = (
                remaining
                if timeout is None
                else min(timeout, remaining)
                if remaining is not None
                else timeout
            )
            if attempt_timeout is not None:
                attempt_timeout = max(0.001, float(attempt_timeout))

            try:
                ip = ipaddress.ip_address(address)
            except ValueError:
                continue

            family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            try:
                if local_address:
                    sock.bind((local_address, 0))
                sock.settimeout(attempt_timeout)
                sock.connect((str(ip), int(port)))
                if socket_options:
                    for option in socket_options:
                        sock.setsockopt(*option)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                peer = sock.getpeername()[0]
                if not self._peer_is_valid(peer, addresses):
                    sock.close()
                    raise httpcore.ConnectError(
                        "Pinned peer address did not match validation."
                    )
                return _PinnedNetworkStream(sock, self._deadline)
            except (socket.timeout, TimeoutError) as exc:
                last_error = exc
                sock.close()
                continue
            except OSError as exc:
                last_error = exc
                sock.close()
                continue

        if isinstance(last_error, (socket.timeout, TimeoutError)):
            raise httpcore.ConnectTimeout(
                "Connection to pinned address timed out."
            ) from last_error
        raise httpcore.ConnectError(
            "Unable to connect to a pinned address."
        ) from last_error

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable | None = None,
    ) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("Unix sockets are not permitted.")

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def _httpcore_header(
    headers: list[tuple[bytes, bytes]] | tuple[tuple[bytes, bytes], ...],
    name: bytes,
) -> str | None:
    for key, value in headers:
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def _content_type_parts(
    headers: list[tuple[bytes, bytes]] | tuple[tuple[bytes, bytes], ...],
) -> tuple[str, dict[str, str]]:
    raw = _httpcore_header(headers, b"content-type")
    if not raw:
        raise SafeHttpFetchError("missing_content_type")
    parts = raw.split(";")
    media_type = parts[0].strip().lower()
    if not media_type:
        raise SafeHttpFetchError("missing_content_type")
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            key, value = part.split("=", 1)
            params[key.strip().lower()] = value.strip().strip('"')
    return media_type, params


def _validate_content_type(
    headers: list[tuple[bytes, bytes]] | tuple[tuple[bytes, bytes], ...],
    allowed: frozenset[str],
) -> tuple[str, dict[str, str]]:
    media_type, params = _content_type_parts(headers)
    if media_type in allowed:
        return media_type, params
    if media_type.endswith("+json") and "application/*+json" in allowed:
        return media_type, params
    raise SafeHttpFetchError("unsupported_content_type")


def _content_length(headers) -> int | None:
    raw = _httpcore_header(headers, b"content-length")
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise SafeHttpFetchError("invalid_content_length") from exc
    if value < 0:
        raise SafeHttpFetchError("invalid_content_length")
    return value


def _content_encoding(headers, allowed: frozenset[str]) -> str:
    raw = _httpcore_header(headers, b"content-encoding")
    encoding = (raw or "identity").strip().lower()
    if "," in encoding or encoding not in allowed:
        raise SafeHttpFetchError("unsupported_content_encoding")
    return encoding


def _decompress_body(data: bytes, encoding: str, max_bytes: int) -> bytes:
    if encoding == "identity":
        if len(data) > max_bytes:
            raise SafeHttpFetchError("response_too_large")
        return data
    wbits = 16 + zlib.MAX_WBITS if encoding == "gzip" else zlib.MAX_WBITS
    try:
        decoder = zlib.decompressobj(wbits)
        output = bytearray()
        pending = data
        while pending:
            remaining = max_bytes + 1 - len(output)
            if remaining <= 0:
                raise SafeHttpFetchError("response_too_large")
            chunk = decoder.decompress(pending, remaining)
            output.extend(chunk)
            if len(output) > max_bytes:
                raise SafeHttpFetchError("response_too_large")
            pending = decoder.unconsumed_tail
            if not pending:
                break
            if not chunk:
                raise SafeHttpFetchError("invalid_compressed_response")
        remaining = max_bytes + 1 - len(output)
        output.extend(decoder.flush(max(1, remaining)))
        if len(output) > max_bytes:
            raise SafeHttpFetchError("response_too_large")
        if not decoder.eof:
            raise SafeHttpFetchError("invalid_compressed_response")
        return bytes(output)
    except zlib.error as exc:
        raise SafeHttpFetchError("invalid_compressed_response") from exc


def _decode_text(data: bytes, params: dict[str, str]) -> str:
    charset = (params.get("charset") or "utf-8").strip().lower()
    try:
        return data.decode(charset)
    except LookupError as exc:
        raise SafeHttpFetchError("unsupported_charset") from exc
    except UnicodeDecodeError as exc:
        raise SafeHttpFetchError("invalid_text_encoding") from exc


def _retry_after_seconds(headers) -> float | None:
    raw = _httpcore_header(headers, b"retry-after")
    if not raw:
        return None
    try:
        value = float(raw.strip())
        return value if value >= 0 else None
    except ValueError:
        from email.utils import parsedate_to_datetime

        try:
            parsed = parsedate_to_datetime(raw)
            return max(0.0, parsed.timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return None


def _is_retryable(exc: SafeHttpFetchError) -> bool:
    if exc.code in {
        "connect_timeout",
        "read_timeout",
        "connection_failed",
        "network_error",
        "timeout",
    }:
        return True
    return exc.code == "http_error" and exc.status in {
        429,
        500,
        502,
        503,
        504,
    }


class SafeHttpClient:
    """Bounded HTTP client that pins validated IPs and redirects safely."""

    __slots__ = (
        "_resolver",
        "_user_agent",
        "_timeout_seconds",
        "_dns_timeout_seconds",
        "_connect_timeout_seconds",
        "_total_timeout_seconds",
        "_max_response_bytes",
        "_max_dns_addresses",
        "_max_connection_attempts",
        "_ssl_context",
        "_execution_budget",
        "_execution_scan_id",
        "_execution_source_id",
    )

    def __init__(
        self,
        *,
        resolver: Resolver | None = None,
        user_agent: str = "AIHubJobDiscovery/1.0",
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        dns_timeout_seconds: float = DEFAULT_DNS_TIMEOUT_SECONDS,
        connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        total_timeout_seconds: float = DEFAULT_TOTAL_TIMEOUT_SECONDS,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        max_dns_addresses: int = MAX_DNS_ADDRESSES,
        max_connection_attempts: int = MAX_CONNECTION_ATTEMPTS,
    ):
        self._resolver = resolver or _default_resolver
        self._user_agent = user_agent
        self._timeout_seconds = float(timeout_seconds)
        self._dns_timeout_seconds = float(dns_timeout_seconds)
        self._connect_timeout_seconds = float(connect_timeout_seconds)
        self._total_timeout_seconds = float(total_timeout_seconds)
        self._max_response_bytes = max(1, int(max_response_bytes))
        self._max_dns_addresses = max(1, int(max_dns_addresses))
        self._max_connection_attempts = max(1, int(max_connection_attempts))
        self._ssl_context = build_ssl_context()
        self._execution_budget: "ExecutionBudget | None" = None
        self._execution_scan_id: "str | None" = None
        self._execution_source_id: "str | None" = None

    def _bind_execution_budget(
        self, budget: "ExecutionBudget", *, scan_id: str, source_id: str
    ) -> None:
        """Bind the orchestrator-issued budget for the current source.

        This is the trusted, out-of-band handoff: connector-controlled
        arguments are never treated as the authoritative budget. Expected
        ``scan_id``/``source_id`` come from orchestration state, not from the
        budget object. A bound client refuses to be rebound until cleared.
        """
        from app.domains.job_discovery.budget import (
            InvalidExecutionBudgetError,
            validate_execution_budget,
        )

        if self._execution_budget is not None:
            raise InvalidExecutionBudgetError(
                "execution budget already bound."
            )
        self._execution_budget = validate_execution_budget(
            budget, scan_id=scan_id, source_id=source_id
        )
        self._execution_scan_id = scan_id
        self._execution_source_id = source_id

    def _clear_execution_budget(self) -> None:
        self._execution_budget = None
        self._execution_scan_id = None
        self._execution_source_id = None

    def _require_execution_budget(self) -> "ExecutionBudget":
        """Return the bound budget, revalidating it against the registry.

        Revalidation on every fetch makes revocation take effect even for a
        budget that was bound earlier, and keeps the expected scan/source ids
        sourced from orchestration state rather than from the budget object.
        """
        from app.domains.job_discovery.budget import (
            validate_execution_budget,
        )

        if (
            self._execution_budget is None
            or self._execution_scan_id is None
            or self._execution_source_id is None
        ):
            raise SafeHttpFetchError("execution_budget_required")
        budget = validate_execution_budget(
            self._execution_budget,
            scan_id=self._execution_scan_id,
            source_id=self._execution_source_id,
        )
        if budget.scan_expired() or budget.source_expired():
            raise SafeHttpFetchError("request_timeout")
        self._execution_budget = budget
        return budget

    def _phase_timeout(self, deadline: Deadline, base: float) -> float:
        remaining = deadline.remaining()
        if remaining <= 0:
            raise SafeHttpFetchError("request_timeout")
        return max(0.001, min(float(base), remaining))

    def _timeout_extensions(self, deadline: Deadline) -> dict:
        return {
            "connect": self._phase_timeout(
                deadline, self._connect_timeout_seconds
            ),
            "read": self._phase_timeout(deadline, self._timeout_seconds),
            "write": self._phase_timeout(deadline, self._timeout_seconds),
            "pool": self._phase_timeout(deadline, self._timeout_seconds),
        }

    def _resolve_execution_context(
        self, policy: FetchPolicy
    ) -> tuple[FetchPolicy, "ExecutionBudget", Deadline]:
        """Resolve the trusted budget and authoritative policy for a hop.

        Every transport entry calls this before DNS, rate-limit waiting, or
        network work. Expected scan/source identifiers come from the
        client-bound orchestration state, never from connector arguments.
        """
        budget = self._require_execution_budget()
        trusted_source = self._execution_source_id
        authoritative = _validate_registered_policy(
            policy, source_id=trusted_source
        )
        if (
            budget.source_id != trusted_source
            or authoritative.source_id != trusted_source
        ):
            raise InvalidFetchPolicyError(
                "policy source does not match the bound execution budget."
            )
        deadline = Deadline.at(
            min(budget.scan_deadline_at, budget.source_deadline_at)
        )
        return authoritative, budget, deadline

    def _acquire_hop_token(self, policy: FetchPolicy) -> None:
        """Acquire exactly one provider token for one outbound hop.

        The limiter and deadline come only from the trusted bound budget and
        authoritative policy; no caller-supplied deadline is accepted.
        """
        authoritative, _budget, deadline = (
            self._resolve_execution_context(policy)
        )
        runtime = authoritative.runtime
        if runtime is None:
            return
        try:
            runtime.before_request(deadline)
        except ProviderRuntimeError as exc:
            raise SafeHttpFetchError(exc.code) from exc

    def _prepare_hop(
        self, url: str, *, policy: FetchPolicy
    ) -> PinnedTarget:
        """Validate, meter, and resolve one hop using the trusted budget."""
        authoritative, _budget, deadline = (
            self._resolve_execution_context(policy)
        )
        if deadline.expired():
            raise SafeHttpFetchError("request_timeout")
        validated = validate_url_syntax(
            url, allowed_hosts=authoritative.allowed_hosts
        )
        self._acquire_hop_token(authoritative)
        return resolve_and_pin(
            validated.url,
            allowed_hosts=authoritative.allowed_hosts,
            resolver=self._resolver,
            deadline=deadline,
            dns_timeout=self._dns_timeout_seconds,
            max_addresses=self._max_dns_addresses,
        )

    def _fetch_bytes_pinned(
        self,
        url: str,
        *,
        policy: FetchPolicy,
        content_types: frozenset[str],
        accept: str,
    ) -> FetchedResponse:
        """Meter, validate, and send exactly one outbound hop.

        The deadline is derived internally from the bound execution budget;
        no caller-supplied deadline is accepted.
        """
        authoritative, _budget, deadline = (
            self._resolve_execution_context(policy)
        )
        target = self._prepare_hop(url, policy=authoritative)
        return self._transmit_pinned_request(
            target,
            deadline=deadline,
            policy=authoritative,
            content_types=content_types,
            accept=accept,
        )

    def _send_pinned_request(
        self,
        url: str,
        *,
        policy: FetchPolicy,
        content_types: frozenset[str],
        accept: str,
    ) -> FetchedResponse:
        """Compatibility entry point; delegates to the enforced hop path."""
        return self._fetch_bytes_pinned(
            url,
            policy=policy,
            content_types=content_types,
            accept=accept,
        )

    def _transmit_pinned_request(
        self,
        target: PinnedTarget,
        *,
        deadline: Deadline,
        policy: FetchPolicy,
        content_types: frozenset[str],
        accept: str,
    ) -> FetchedResponse:
        """Perform the pinned connection under the trusted budget.

        Direct callers are revalidated: the policy must be the registered
        authoritative policy for the bound source, the supplied deadline must
        equal the budget-derived expiry, and the target must remain inside the
        policy allowlist with public pinned addresses. Timeouts use the
        budget-derived deadline, never the caller-supplied value.
        """
        authoritative, _budget, expected_deadline = (
            self._resolve_execution_context(policy)
        )
        if deadline.expires_at != expected_deadline.expires_at:
            raise SafeHttpFetchError("invalid_transport_deadline")
        validated = validate_url_syntax(
            target.url, allowed_hosts=authoritative.allowed_hosts
        )
        if target.host != validated.host:
            raise UnsafeUrlError("host_not_allowed")
        if not target.addresses or target.selected not in target.addresses:
            raise UnsafeUrlError("unsafe_ip")
        for address in target.addresses:
            if not is_public_ip(address):
                raise UnsafeUrlError("unsafe_ip")
        effective_deadline = expected_deadline
        pin = {(target.host, target.port): target.addresses}
        backend = PinnedNetworkBackend(
            pin,
            deadline=effective_deadline,
            max_attempts=self._max_connection_attempts,
        )
        try:
            with httpcore.ConnectionPool(
                ssl_context=self._ssl_context,
                network_backend=backend,
                max_connections=1,
                max_keepalive_connections=0,
                keepalive_expiry=0.0,
                http1=True,
                http2=False,
                retries=0,
            ) as pool:
                with pool.stream(
                    "GET",
                    target.url,
                    headers={
                        "User-Agent": self._user_agent,
                        "Accept": accept,
                    },
                    extensions={
                        "timeout": self._timeout_extensions(
                            effective_deadline
                        )
                    },
                ) as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        raise _RedirectRequired(
                            _httpcore_header(response.headers, b"location"),
                            response.status,
                            base_url=target.url,
                        )
                    if response.status != 200:
                        raise SafeHttpFetchError(
                            "http_error",
                            status=response.status,
                            retry_after_seconds=_retry_after_seconds(
                                response.headers
                            ),
                        )
                    _validate_content_type(response.headers, content_types)
                    length = _content_length(response.headers)
                    if (
                        length is not None
                        and length
                        > authoritative.max_encoded_response_bytes
                    ):
                        raise SafeHttpFetchError("response_too_large")
                    data = bytearray()
                    for chunk in response.iter_stream():
                        if effective_deadline.expired():
                            raise SafeHttpFetchError("request_timeout")
                        data.extend(chunk)
                        if (
                            len(data)
                            > authoritative.max_encoded_response_bytes
                        ):
                            raise SafeHttpFetchError("response_too_large")
                    return FetchedResponse(
                        body=bytes(data),
                        status=response.status,
                        headers=tuple(response.headers),
                    )
        except UnsafeUrlError:
            raise
        except httpcore.ConnectTimeout as exc:
            raise SafeHttpFetchError("connect_timeout") from exc
        except httpcore.ConnectError as exc:
            raise SafeHttpFetchError("connection_failed") from exc
        except httpcore.ReadTimeout as exc:
            raise SafeHttpFetchError("read_timeout") from exc
        except httpcore.ReadError as exc:
            raise SafeHttpFetchError("read_failed") from exc
        except httpcore.WriteTimeout as exc:
            raise SafeHttpFetchError("write_timeout") from exc
        except httpcore.WriteError as exc:
            raise SafeHttpFetchError("write_failed") from exc
        except httpcore.PoolTimeout as exc:
            raise SafeHttpFetchError("pool_timeout") from exc
        except httpcore.ConnectionNotAvailable as exc:
            raise SafeHttpFetchError("connection_unavailable") from exc
        except httpcore.TimeoutException as exc:
            raise SafeHttpFetchError("timeout") from exc
        except httpcore.NetworkError as exc:
            raise SafeHttpFetchError("network_error") from exc
        except (httpcore.ProtocolError, httpcore.ProxyError) as exc:
            raise SafeHttpFetchError("protocol_error") from exc
        except httpcore.UnsupportedProtocol as exc:
            raise SafeHttpFetchError("unsupported_protocol") from exc

    def _fetch_bytes_once(
        self,
        url: str,
        *,
        policy: FetchPolicy,
        content_types: frozenset[str],
        accept: str,
    ) -> FetchedResponse:
        authoritative, _budget, deadline = (
            self._resolve_execution_context(policy)
        )
        current_url = url
        redirects = 0

        while True:
            self._require_execution_budget()
            if deadline.expired():
                raise SafeHttpFetchError("request_timeout")

            try:
                raw = self._fetch_bytes_pinned(
                    current_url,
                    policy=authoritative,
                    content_types=content_types,
                    accept=accept,
                )
                _validate_content_type(raw.headers, content_types)
                length = _content_length(raw.headers)
                if (
                    length is not None
                    and length > authoritative.max_encoded_response_bytes
                ):
                    raise SafeHttpFetchError("response_too_large")
                encoding = _content_encoding(
                    raw.headers,
                    authoritative.allowed_content_encodings,
                )
                body = _decompress_body(
                    raw.body,
                    encoding,
                    authoritative.max_decoded_response_bytes,
                )
                return FetchedResponse(
                    body=body, status=raw.status, headers=raw.headers
                )
            except _RedirectRequired as exc:
                if not exc.location:
                    raise SafeHttpFetchError(
                        "redirect_without_location", status=exc.status
                    ) from exc
                if redirects >= authoritative.max_redirects:
                    raise SafeHttpFetchError(
                        "too_many_redirects", status=exc.status
                    ) from exc
                current_url = urljoin(
                    exc.base_url or current_url, exc.location
                )
                redirects += 1
                continue

    def _fetch_bytes(
        self,
        url: str,
        *,
        policy: FetchPolicy,
        source_id: str,
        content_types: frozenset[str],
        accept: str,
    ) -> FetchedResponse:
        if not isinstance(policy, FetchPolicy):
            raise InvalidFetchPolicyError("FetchPolicy is required.")
        authoritative = _validate_registered_policy(
            policy, source_id=source_id
        )
        budget = self._require_execution_budget()
        if (
            source_id != self._execution_source_id
            or authoritative.source_id != self._execution_source_id
            or budget.source_id != self._execution_source_id
        ):
            raise InvalidFetchPolicyError(
                "source does not match the bound execution budget."
            )
        runtime = authoritative.runtime
        attempt = 0
        while True:
            try:
                response = self._fetch_bytes_once(
                    url,
                    policy=authoritative,
                    content_types=content_types,
                    accept=accept,
                )
                if runtime is not None:
                    runtime.record_success()
                return response
            except SafeHttpFetchError as exc:
                if runtime is None or not _is_retryable(exc):
                    raise
                runtime.record_failure()
                use_deadline = Deadline.at(
                    min(
                        budget.scan_deadline_at,
                        budget.source_deadline_at,
                    )
                )
                delay = runtime.retry_delay(
                    attempt,
                    retry_after_seconds=exc.retry_after_seconds,
                    deadline=use_deadline,
                )
                if delay is None:
                    raise
                if use_deadline.expired():
                    raise
                time.sleep(min(delay, use_deadline.remaining()))
                attempt += 1

    def fetch_text(
        self,
        url: str,
        *,
        policy: FetchPolicy,
        source_id: str,
    ) -> tuple[str, int]:
        response = self._fetch_bytes(
            url,
            policy=policy,
            source_id=source_id,
            content_types=policy.text_content_types,
            accept=", ".join(sorted(policy.text_content_types)),
        )
        _, params = _content_type_parts(response.headers)
        return _decode_text(response.body, params), response.status

    def fetch_json(
        self,
        url: str,
        *,
        policy: FetchPolicy,
        source_id: str,
    ) -> tuple[dict | list, int]:
        response = self._fetch_bytes(
            url,
            policy=policy,
            source_id=source_id,
            content_types=policy.json_content_types,
            accept=", ".join(sorted(policy.json_content_types)),
        )
        try:
            payload = json.loads(response.body)
        except (ValueError, UnicodeDecodeError) as exc:
            raise SafeHttpFetchError("invalid_json") from exc
        if not isinstance(payload, (dict, list)):
            raise SafeHttpFetchError("unexpected_json_shape")
        return payload, response.status


class _RedirectRequired(Exception):
    def __init__(
        self,
        location: str | None,
        status: int,
        *,
        base_url: str | None = None,
    ):
        super().__init__("Redirect")
        self.location = location
        self.status = status
        self.base_url = base_url


def build_safe_http_client(
    settings: Settings,
    *,
    resolver: Resolver | None = None,
) -> SafeHttpClient:
    """Build the shared SSRF-safe client with configured limits.

    The production factory constructs the pinned client only. It does not
    accept an injected HTTP client or transport, so production code cannot
    select an unpinned connection path.

    Connectors must not call this factory or construct clients directly; the
    W-02 guard rejects those patterns. A client created here has no bound
    execution budget and every transport entry fails closed until scan
    orchestration binds one.
    """
    return SafeHttpClient(
        resolver=resolver,
        user_agent=settings.job_discovery_user_agent,
        timeout_seconds=settings.job_discovery_http_timeout_seconds,
        dns_timeout_seconds=settings.job_discovery_dns_timeout_seconds,
        connect_timeout_seconds=settings.job_discovery_connect_timeout_seconds,
        total_timeout_seconds=settings.job_discovery_total_timeout_seconds,
        max_response_bytes=settings.job_discovery_max_response_bytes,
        max_dns_addresses=settings.job_discovery_max_dns_addresses,
        max_connection_attempts=(
            settings.job_discovery_max_connection_attempts
        ),
    )

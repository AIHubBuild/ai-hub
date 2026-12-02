"""In-process connector registry.

Built-in production connectors are registered at application startup.
Tests register deterministic fake connectors and clear the registry
afterwards.
"""

from __future__ import annotations

from threading import Lock

from app.domains.job_discovery.connectors.base import JobConnector

_CONNECTORS: dict[str, JobConnector] = {}
_LOCK = Lock()


def register_connector(connector: JobConnector) -> None:
    provider = (getattr(connector, "provider", "") or "").strip()
    if not provider:
        raise ValueError("connector.provider must not be empty")
    with _LOCK:
        if provider in _CONNECTORS:
            raise ValueError(f"connector already registered: {provider}")
        _CONNECTORS[provider] = connector


def get_connector(provider: str) -> JobConnector | None:
    with _LOCK:
        return _CONNECTORS.get(provider)


def registered_providers() -> frozenset[str]:
    with _LOCK:
        return frozenset(_CONNECTORS)


def clear_connectors() -> None:
    """Test helper: remove all registrations."""
    with _LOCK:
        _CONNECTORS.clear()

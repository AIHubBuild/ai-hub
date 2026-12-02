"""Connector registry contract tests."""

import pytest

from app.domains.job_discovery.connectors import (
    get_connector,
    register_connector,
    registered_providers,
)

from tests.job_discovery_helpers import FakeConnector, clean_registry


def test_register_get_and_clear_connector(clean_registry):
    connector = FakeConnector(provider="greenhouse")
    register_connector(connector)

    assert get_connector("greenhouse") is connector
    assert registered_providers() == frozenset({"greenhouse"})
    assert get_connector("lever") is None


def test_duplicate_provider_registration_is_rejected(clean_registry):
    register_connector(FakeConnector(provider="greenhouse"))
    with pytest.raises(ValueError):
        register_connector(FakeConnector(provider="greenhouse"))


def test_connector_without_provider_is_rejected(clean_registry):
    connector = FakeConnector(provider="")
    with pytest.raises(ValueError):
        register_connector(connector)

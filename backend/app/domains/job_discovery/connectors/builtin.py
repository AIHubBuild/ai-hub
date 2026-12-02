"""Registration of the built-in production connectors."""

from __future__ import annotations

from app.domains.job_discovery.connectors.greenhouse import (
    GreenhouseConnector,
)
from app.domains.job_discovery.connectors.lever import LeverConnector
from app.domains.job_discovery.connectors.registry import (
    get_connector,
    register_connector,
)


def register_builtin_connectors() -> None:
    """Register Greenhouse and Lever once per process."""
    for connector in (GreenhouseConnector(), LeverConnector()):
        if get_connector(connector.provider) is None:
            register_connector(connector)

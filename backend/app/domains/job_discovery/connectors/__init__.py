"""Job source connector contracts and registry."""

from app.domains.job_discovery.connectors.base import (
    CareerSourceRef,
    ConnectorError,
    ConnectorResult,
    JobConnector,
    NormalizedJobPosting,
)
from app.domains.job_discovery.connectors.registry import (
    clear_connectors,
    get_connector,
    register_connector,
    registered_providers,
)


def register_builtin_connectors() -> None:
    """Register the built-in production connectors once per process."""
    from app.domains.job_discovery.connectors.builtin import (
        register_builtin_connectors as _register,
    )

    _register()


__all__ = [
    "CareerSourceRef",
    "ConnectorError",
    "ConnectorResult",
    "JobConnector",
    "NormalizedJobPosting",
    "clear_connectors",
    "get_connector",
    "register_builtin_connectors",
    "register_connector",
    "registered_providers",
]

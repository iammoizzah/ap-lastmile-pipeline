"""Chooses the ERP connector for a tenant from its config. This is the one place a real
connector gets wired in; routes receive the factory through a FastAPI dependency, so
tests (and demos) can swap in a scripted mock."""
from typing import Callable

from app.connectors.erp import ErpConnector
from app.connectors.mock_erp import MockErpConnector
from app.database import SessionLocal

ConnectorFactory = Callable[[dict], ErpConnector]


def build_erp_connector(config: dict) -> ErpConnector:
    erp = config.get("erp") or {}
    kind = erp.get("connector", "mock")
    if kind == "mock":
        return MockErpConnector(SessionLocal, failure_rate=float(erp.get("failure_rate", 0.0)),
                                timeout_rate=float(erp.get("timeout_rate", 0.0)))
    raise ValueError(f"No ERP connector called {kind!r} is installed")


def get_erp_connector_factory() -> ConnectorFactory:
    """FastAPI dependency. Override it in tests to inject a scripted connector."""
    return build_erp_connector

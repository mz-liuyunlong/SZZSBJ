"""WooCommerce catalog migration contract.

Synthetic static/driver test: the migration is executed against an in-memory
fake bind so no database is required.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.modules.iam.permission_catalog_v2 import PERMISSION_DEFINITIONS
from app.modules.woocommerce_products.permissions import CATALOG_VIEW

BACKEND_ROOT = Path(__file__).resolve().parents[3]
MIGRATION = (
    BACKEND_ROOT / "alembic" / "versions" / "20261218_0125_woocommerce_catalog_permission.py"
)
PREVIOUS = "20261216_0124_pmc_wfs_lingxing_shipments"


class _Bind:
    def __init__(self, scalar=0):
        self.calls: list[tuple[str, dict]] = []
        self._scalar = scalar

    def execute(self, statement, params=None):
        self.calls.append((str(statement), params or {}))

    def scalar(self, statement, params=None):
        self.calls.append((str(statement), params or {}))
        return self._scalar


def _module():
    spec = importlib.util.spec_from_file_location("woo_catalog_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_revision_chain_and_key_match_catalog() -> None:
    module = _module()
    assert module.revision == "20261218_0125_woocommerce_catalog_permission"
    assert module.down_revision == PREVIOUS
    assert module.KEY == CATALOG_VIEW
    definition = next(
        item for item in PERMISSION_DEFINITIONS if item.permission_key == CATALOG_VIEW
    )
    assert definition.permission_type == "page"
    assert definition.module_key == "products"
    assert definition.page_key == "products_woocommerce_product_management"
    assert definition.sort_order == 20025


def test_upgrade_only_registers_the_permission_key() -> None:
    module = _module()
    bind = _Bind()
    module.op = SimpleNamespace(get_bind=lambda: bind)
    module.upgrade()
    assert len(bind.calls) == 1
    sql, params = bind.calls[0]
    assert "INSERT INTO app_permissions" in sql
    assert "app_role_permissions" not in sql
    assert "app_user_roles" not in sql
    assert "app_roles" not in sql
    assert "ON CONFLICT (permission_key) DO NOTHING" in sql
    assert params == {"key": CATALOG_VIEW}
    for token in ("products_woocommerce_product_management", "20025", "独立站产品", "'page'"):
        assert token in sql


def test_0124_downgrade_refuses_when_permission_is_assigned_to_a_role() -> None:
    module = _module()
    bind = _Bind(scalar=1)
    module.op = SimpleNamespace(get_bind=lambda: bind)
    with pytest.raises(RuntimeError, match="Remove assigned"):
        module.downgrade()
    assert any("app_role_permissions" in sql.lower() for sql, _ in bind.calls)
    assert not any("DELETE FROM app_permissions" in sql for sql, _ in bind.calls)


def test_0124_downgrade_deletes_only_the_permission_key_when_unassigned() -> None:
    module = _module()
    bind = _Bind(scalar=0)
    module.op = SimpleNamespace(get_bind=lambda: bind)
    module.downgrade()
    deletes = [(sql, params) for sql, params in bind.calls if "DELETE FROM app_permissions" in sql]
    assert len(deletes) == 1
    assert deletes[0][1] == {"key": CATALOG_VIEW}
    assert "app_role_permissions" not in deletes[0][0]

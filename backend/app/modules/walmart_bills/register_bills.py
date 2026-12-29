"""Idempotent IAM catalog registration. Does not grant permissions to any role."""

from dataclasses import asdict

from sqlalchemy import text

from app.db.session import get_session_factory
from app.modules.iam.permission_catalog_v2 import PERMISSION_DEFINITIONS


def main() -> None:
    definitions = [
        asdict(p) for p in PERMISSION_DEFINITIONS if p.page_key == "finance_settlement_bills"
    ]
    if len(definitions) != 3:
        raise RuntimeError("BILL_CATALOG_INVALID")
    with get_session_factory()() as db:
        db.execute(
            text("""INSERT INTO app_permissions
        (permission_key,name,group_key,description,permission_type,module_key,page_key,
        action_key,field_key,risk_level,sort_order,is_active,created_at,updated_at)
        VALUES (:permission_key,:name,:module_key,:description,:permission_type,:module_key,
        :page_key,:action_key,:field_key,:risk_level,:sort_order,true,now(),now())
        ON CONFLICT(permission_key) DO NOTHING"""),
            definitions,
        )
        db.commit()


if __name__ == "__main__":
    main()

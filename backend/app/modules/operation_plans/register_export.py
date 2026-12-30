"""Register the export action on existing installations. Never assign it to roles."""

from dataclasses import asdict

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.modules.iam.permission_catalog_v2 import PERMISSION_DEFINITIONS

EXPORT_PERMISSION = "action:operations:plan:export"


def register_export(session: Session) -> None:
    (definition,) = (p for p in PERMISSION_DEFINITIONS if p.permission_key == EXPORT_PERMISSION)
    session.execute(
        text("""
            INSERT INTO app_permissions (
                permission_key, name, group_key, description, permission_type, module_key,
                page_key, action_key, field_key, risk_level, sort_order, is_active,
                created_at, updated_at
            ) VALUES (
                :permission_key, :name, :module_key, :description, :permission_type, :module_key,
                :page_key, :action_key, :field_key, :risk_level, :sort_order, true, now(), now()
            ) ON CONFLICT (permission_key) DO NOTHING
        """),
        asdict(definition),
    )


if __name__ == "__main__":
    with get_session_factory().begin() as session:
        register_export(session)

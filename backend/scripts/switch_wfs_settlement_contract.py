"""Explicit, offline WFS catalog cutover; never invoked automatically.

Stop WFS dispatch and drain all queued/running WFS work first. The operator
must separately authorize the cutover, and re-enable outbound only after
all relevant consumers run the new release.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db.session import get_session_factory  # noqa: E402
from app.modules.integration_sync.models import (  # noqa: E402
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncLock,
    IntegrationSyncRun,
)
from app.modules.integration_sync.wfs_catalog import (  # noqa: E402
    WFS_SETTLEMENT_SYNC_SPEC,
    WFS_SETTLEMENT_V2_SPEC,
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("version", choices=("v1", "v2"))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.apply and os.getenv("WFS_CONTRACT_SWITCH_AUTHORIZED") != "true":
        print("STOP=AUTHORIZATION_REQUIRED")
        return 2
    target = WFS_SETTLEMENT_V2_SPEC if args.version == "v2" else WFS_SETTLEMENT_SYNC_SPEC
    with get_session_factory()() as session:
        try:
            interface = session.scalar(
                select(IntegrationInterface)
                .where(
                    IntegrationInterface.provider == "lingxing",
                    IntegrationInterface.interface_key == target.interface_key,
                )
                .with_for_update()
            )
            if interface is None:
                raise ValueError("WFS_INTERFACE_NOT_FOUND")
            known = {
                (spec.endpoint_path, spec.handler_key, version)
                for spec, version in (
                    (WFS_SETTLEMENT_SYNC_SPEC, "v1"),
                    (WFS_SETTLEMENT_V2_SPEC, "v2"),
                )
            }
            if (
                interface.endpoint_path,
                interface.handler_key,
                interface.contract_version,
            ) not in known or interface.method != "POST":
                raise ValueError("WFS_UNKNOWN_CURRENT_CONTRACT")
            configs = session.scalars(
                select(IntegrationSyncConfig)
                .where(IntegrationSyncConfig.interface_id == interface.id)
                .with_for_update()
            ).all()
            if interface.outbound_enabled or any(c.schedule_enabled for c in configs):
                raise ValueError("WFS_DISABLE_OUTBOUND_AND_SCHEDULE_FIRST")
            active = session.scalar(
                select(IntegrationSyncRun.id)
                .where(
                    IntegrationSyncRun.provider == "lingxing",
                    IntegrationSyncRun.interface_key == target.interface_key,
                    IntegrationSyncRun.status.in_(("queued", "running")),
                )
                .limit(1)
            )
            lock = session.scalar(
                select(IntegrationSyncLock.id)
                .where(
                    IntegrationSyncLock.provider == "lingxing",
                    IntegrationSyncLock.interface_key == target.interface_key,
                )
                .limit(1)
            )
            if active is not None or lock is not None:
                raise ValueError("WFS_DRAIN_TASKS_AND_LOCK_FIRST")
            conflict = session.scalar(
                select(IntegrationInterface.id).where(
                    IntegrationInterface.provider == "lingxing",
                    IntegrationInterface.method == "POST",
                    IntegrationInterface.endpoint_path == target.endpoint_path,
                    IntegrationInterface.id != interface.id,
                )
            )
            if conflict is not None:
                raise ValueError("WFS_ENDPOINT_ALREADY_REGISTERED")
            print(f"CURRENT_VERSION={interface.contract_version}")
            print(f"TARGET_VERSION={args.version}")
            print(f"CONFIG_COUNT={len(configs)}")
            if args.apply:
                interface.endpoint_path = target.endpoint_path
                interface.handler_key = target.handler_key
                interface.contract_version = args.version
                session.commit()
                print("CONTRACT_SWITCHED=YES")
            else:
                session.rollback()
                print("CONTRACT_SWITCHED=NO")
            print("OUTBOUND_ENABLED=NO")
            print("SCHEDULE_ENABLED=NO")
        except ValueError as exc:
            session.rollback()
            print(f"STOP={exc}")
            return 2
        except Exception:
            session.rollback()
            print("STOP=WFS_CONTRACT_SWITCH_FAILED")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

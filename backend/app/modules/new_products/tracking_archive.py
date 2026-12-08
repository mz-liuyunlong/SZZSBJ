"""Tracking-only archive state: latest audited event per exact Listing identity.

The application event table is the authority. No MART, purchase, or listing
management archive mutation is performed. State survives refresh and deployment.
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import text

from app.core.api import ApiError

EVENT = "tracking_archive_state_v1"
EMPTY = {"archived": False, "version": 0}


def states(db, keys):
    result = {}
    keys = list(dict.fromkeys(keys))
    statement = text("""
        WITH wanted AS (
          SELECT a,s,i FROM jsonb_to_recordset(CAST(:wanted AS jsonb))
          AS w(a text,s text,i text)
        )
        SELECT w.a,w.s,w.i,e.payload_json,e.actor_id,e.created_at
        FROM wanted w
        JOIN LATERAL (
          SELECT payload_json,actor_id,created_at
          FROM biz_new_product_action_events e
          WHERE e.source_account_ref=w.a AND e.store_id=w.s AND e.item_id=w.i
            AND e.event_type=:event
          ORDER BY (e.payload_json->>'version')::bigint DESC, e.created_at DESC, e.id DESC LIMIT 1
        ) e ON TRUE
    """)
    for offset in range(0, len(keys), 200):
        batch = keys[offset : offset + 200]
        rows = db.execute(
            statement,
            {
                "wanted": json.dumps([{"a": a, "s": s, "i": i} for a, s, i in batch]),
                "event": EVENT,
            },
        ).mappings()
        for row in rows:
            value = row["payload_json"]
            if (
                not isinstance(value, dict)
                or type(value.get("archived")) is not bool
                or type(value.get("version")) is not int
                or value["version"] < 1
            ):
                raise ApiError(code="NP_TRACKING_ARCHIVE_CORRUPT", status_code=409)
            result[(row["a"], row["s"], row["i"])] = {
                "archived": value["archived"],
                "version": value["version"],
                "reason": value.get("reason", ""),
                "actor": row["actor_id"],
                "updated_at": row["created_at"].isoformat()
                if isinstance(row["created_at"], datetime)
                else None,
            }
    return result


def lock(db, key):
    # Same lock as result edits; neither action can race with the other.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": "PR337_TRACKING_" + ":".join(key)},
    )


def save(db, source, accounts, payload, actor, request_id):
    from .service import NewProductService
    from .tracking_read import _projection

    key = (payload.source_account_ref, payload.store_id, payload.item_id)
    if key[0] not in accounts:
        raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
    try:
        lock(db, key)
        # Validate actual tracking enrollment, not merely a matching SKU or Listing.
        if not any(
            tuple(r["identity"]) == key
            for r in _projection(source, db, accounts, archive_status="all")
        ):
            raise ApiError(
                code="NP_TRACKING_NOT_FOUND", status_code=404, message="商品不在打品跟踪范围内"
            )
        previous = states(db, [key]).get(key, EMPTY)
        if previous["version"] != payload.expected_version:
            raise ApiError(
                code="NP_TRACKING_ARCHIVE_CONFLICT",
                status_code=409,
                message="归档状态已变化，请刷新后重试",
            )
        if previous["archived"] == payload.archived:
            db.commit()
            return previous
        value = {
            "archived": payload.archived,
            "version": previous["version"] + 1,
            "reason": payload.reason.strip(),
            "before": previous,
            "request_id": request_id,
        }
        NewProductService(db, read_session=source)._event(*key, EVENT, actor, value)
        db.flush()
        answer = states(db, [key])[key]
        db.commit()
        return answer
    except Exception:
        db.rollback()
        raise
